"""多源文献检索服务：
- 支持双模式：
  1. fast（关键词检索）：免 LLM 阻塞，并发检索多源、流式按源增量返回、支持分页（offset/page）与大结果集；
  2. ai（AI 检索）：先拆解多组检索式（保留中文原词以兼顾中文文献）→ 并发流式返回多源结果 → 异步补充 AI 相关性评分与推荐理由；
- 跨源 DOI / 归一化标题去重合并（补全 venue、最大引用数、高影响力引用、近两年被引、社区点赞、合并开放 PDF 链接与命中源列表）；
- 支持按需对任意检索结果集运行 AI 评分（score_candidates_batch）。
"""

from __future__ import annotations

from datetime import UTC, datetime
import queue
import re
import threading
import time
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from typing import Any, Literal

from paper_agent import llm
from paper_agent.library import Library
from paper_agent.models import Paper, merge_papers, normalize_title
from paper_agent.projects import ProjectStore
from paper_agent.server import deps
from paper_agent.sources import DEFAULT_SOURCE_ENABLED, SOURCE_META, SOURCE_MODULES
from paper_agent.tools import filter_valid_papers, search_source_tool

DiscoverMode = Literal["fast", "ai"]
DiscoverSort = Literal["relevance", "citations", "hot", "newest", "pdf_first", "ai_score"]

_CJK_RE = re.compile(r"[\u4e00-\u9fff]")

_DECOMPOSE_PROMPT = """你是学术文献检索专家。将用户的研究问题拆解为 2~3 条精准、互补的英文学术检索式（每条 3~7 个核心英文学术关键词，适合 OpenAlex / Semantic Scholar / Crossref / DBLP / arXiv 检索）。
严格输出 JSON：
{"queries": ["english query 1", "english query 2"], "year_from": 2021, "focus": "一句话中文概括核心检索方向"}
规则：
- 若用户未指定年份，year_from 返回 null；
- 不要使用复杂的布尔括号语法，保持干净的英文专业术语组合。"""

_SCORE_PROMPT = """你是严谨的科研课题文献初筛专家。针对用户的研究问题，对下方候选论文逐篇进行相关性评分（1~10分，整数）并给出一句简洁直白的中文推荐理由（20~45字，指出为什么值得读或与课题的切入点）。
严格输出 JSON：
{"items": [{"id": "候选paper_id", "score": 9, "reason": "一句话推荐理由"}]}
只输出合法 JSON，不要多余解释。"""


def _fallback_models(cfg: dict, failed_model: str) -> list[dict]:
    models = (cfg.get("llm") or {}).get("models") or []
    return [m for m in models if isinstance(m, dict) and m.get("id") and m.get("id") != failed_model]


def _is_source_enabled(cfg: dict, name: str) -> bool:
    src_cfg = (cfg.get("sources") or {}).get(name)
    if isinstance(src_cfg, bool):
        return src_cfg
    if isinstance(src_cfg, dict) and "enabled" in src_cfg:
        return bool(src_cfg["enabled"])
    return DEFAULT_SOURCE_ENABLED.get(name, True)


def _source_opt(cfg: dict, name: str, key: str) -> str:
    src_cfg = (cfg.get("sources") or {}).get(name)
    if isinstance(src_cfg, dict):
        return str(src_cfg.get(key) or "").strip()
    return ""


def _compute_hot_metrics(p: Paper, *, current_year: int | None = None) -> tuple[float, float]:
    """计算近期热度分与年均被引，用以替代学术 API 普遍缺失的单篇下载量指标。"""
    now_yr = current_year or datetime.now(UTC).year
    age = max(1, now_yr - (p.year or now_yr) + 1)
    cites = max(0, int(p.citations or 0))
    velocity = round(cites / age, 1)
    recent = max(0, int(p.recent_citations or 0))
    influential = max(0, int(p.influential_citations or 0))
    upvotes = max(0, int(p.upvotes or 0))
    fresh_bonus = 12.0 if (p.year is not None and p.year >= now_yr - 1 and (cites >= 5 or upvotes >= 5)) else 0.0
    hot_score = round(velocity * 1.0 + recent * 0.6 + influential * 3.0 + upvotes * 2.5 + fresh_bonus, 2)
    return hot_score, velocity


def _sort_candidates(items: list[dict[str, Any]], sort: str) -> list[dict[str, Any]]:
    if sort == "citations":
        return sorted(
            items,
            key=lambda x: (
                int(x.get("citations") if x.get("citations") is not None else -1),
                float(x.get("hot_score") or 0.0),
                int(x.get("year") or 0),
            ),
            reverse=True,
        )
    if sort == "hot":
        return sorted(
            items,
            key=lambda x: (
                float(x.get("hot_score") or 0.0),
                int(x.get("citations") if x.get("citations") is not None else -1),
                int(x.get("year") or 0),
            ),
            reverse=True,
        )
    if sort == "newest":
        return sorted(
            items,
            key=lambda x: (
                int(x.get("year") or 0),
                float(x.get("hot_score") or 0.0),
                int(x.get("citations") if x.get("citations") is not None else -1),
            ),
            reverse=True,
        )
    if sort == "pdf_first":
        return sorted(
            items,
            key=lambda x: (
                1 if x.get("has_pdf") else 0,
                float(x.get("_rrf_score") or 0.0),
                int(x.get("citations") if x.get("citations") is not None else -1),
            ),
            reverse=True,
        )
    if sort == "ai_score":
        return sorted(
            items,
            key=lambda x: (
                1 if x.get("ai_scored") else 0,
                int(x.get("score") or 0),
                float(x.get("hot_score") or 0.0),
                int(x.get("citations") if x.get("citations") is not None else -1),
            ),
            reverse=True,
        )
    # relevance: 多源 RRF 融合排序 + 同被引热度微调
    return sorted(
        items,
        key=lambda x: (
            float(x.get("_rrf_score") or 0.0),
            len(x.get("matched_sources") or []),
            float(x.get("hot_score") or 0.0),
        ),
        reverse=True,
    )


def _strip_internal(items: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return [{k: v for k, v in it.items() if not k.startswith("_")} for it in items]


def _decompose_queries(
    query: str, *, cfg: dict, model_override: str | None = None
) -> tuple[dict[str, Any], llm.ModelAccessError | None]:
    raw = query.strip()
    fallback = {"queries": [raw], "year_from": None, "focus": raw, "decomposed": False}
    try:
        llm_cfg = {**cfg, "llm": {**(cfg.get("llm") or {}), **({"model": model_override} if model_override else {})}}
        chunks: list[str] = []
        for ev in llm.stream_chat_with_tools(
            [
                {"role": "system", "content": _DECOMPOSE_PROMPT},
                {"role": "user", "content": f"研究问题：{raw}"},
            ],
            tools=None,
            max_tokens=4096,
            temperature=0.1,
            cfg=llm_cfg,
            thinking=False,
            timeout=35,
        ):
            if ev["type"] == "content":
                chunks.append(ev["delta"])
        parsed = llm.parse_json_reply("".join(chunks))
        qs = [str(q).strip() for q in (parsed.get("queries") or []) if str(q).strip()][:3]
        if not qs:
            return fallback, None
        yf = parsed.get("year_from")
        if not isinstance(yf, int) or not (1950 <= yf <= 2030):
            yf = None
        return {
            "queries": qs,
            "year_from": yf,
            "focus": str(parsed.get("focus") or raw).strip(),
            "decomposed": True,
        }, None
    except llm.ModelAccessError as exc:
        return fallback, exc
    except Exception:
        return fallback, None


def _heuristic_score(paper: Paper, query: str) -> tuple[int, str]:
    q_words = set(re.findall(r"[a-z0-9]{3,}|[\u4e00-\u9fff]{2,}", query.lower()))
    hay = f"{paper.title} {paper.abstract} {paper.venue}".lower()
    hits = sum(1 for w in q_words if w in hay) if q_words else 1
    score = 6 + min(3, hits)
    if paper.pdf_urls:
        score = min(10, score + 1)
    if (paper.citations or 0) >= 50:
        score = min(10, score + 1)
    bits = []
    if paper.year:
        bits.append(f"{paper.year} 年发表")
    if paper.venue:
        bits.append(paper.venue[:36])
    if paper.citations:
        bits.append(f"被引 {paper.citations} 次")
    if paper.pdf_urls:
        bits.append("提供开放全文 PDF")
    else:
        bits.append("含摘要题录")
    return score, "；".join(bits) + "，与检索关键词匹配。"


def _score_candidates(
    query: str,
    candidates: list[dict[str, Any]],
    *,
    cfg: dict,
    model_override: str | None = None,
    top_n: int = 24,
) -> tuple[list[dict[str, Any]], llm.ModelAccessError | None]:
    if not candidates:
        return candidates, None
    top = candidates[:top_n]
    lines = []
    for c in top:
        abs_snip = re.sub(r"\s+", " ", (c.get("abstract") or "")).strip()[:260]
        lines.append(
            f"- id: {c['source_id']} | year: {c.get('year') or '?'} | cites: {c.get('citations') or 0}"
            f" | venue: {(c.get('venue') or '')[:40]} | title: {c['title']} | abstract: {abs_snip}"
        )
    scored_map: dict[str, tuple[int, str]] = {}
    model_err: llm.ModelAccessError | None = None
    try:
        llm_cfg = {**cfg, "llm": {**(cfg.get("llm") or {}), **({"model": model_override} if model_override else {})}}
        chunks: list[str] = []
        for ev in llm.stream_chat_with_tools(
            [
                {"role": "system", "content": _SCORE_PROMPT},
                {"role": "user", "content": f"研究问题：{query}\n\n候选论文：\n" + "\n".join(lines)},
            ],
            tools=None,
            max_tokens=8192,
            temperature=0.1,
            cfg=llm_cfg,
            thinking=False,
            timeout=50,
        ):
            if ev["type"] == "content":
                chunks.append(ev["delta"])
        parsed = llm.parse_json_reply("".join(chunks))
        for item in parsed.get("items") or []:
            if not isinstance(item, dict):
                continue
            sid = str(item.get("id") or "").strip()
            reason = str(item.get("reason") or "").strip()
            try:
                sc = max(1, min(10, int(item.get("score") or 7)))
            except (TypeError, ValueError):
                sc = 7
            if sid and reason:
                scored_map[sid] = (sc, reason[:140])
    except llm.ModelAccessError as exc:
        model_err = exc
        scored_map = {}
    except Exception:
        scored_map = {}

    for c in candidates:
        sid = c["source_id"]
        if sid in scored_map:
            c["score"], c["reason"] = scored_map[sid]
            c["ai_scored"] = True
        else:
            p = Paper(
                source=c["source"],
                source_id=sid,
                title=c["title"],
                abstract=c.get("abstract", ""),
                year=c.get("year"),
                citations=c.get("citations"),
                pdf_urls=c.get("pdf_urls") or [],
                venue=c.get("venue") or "",
            )
            c["score"], c["reason"] = _heuristic_score(p, query)
            c["ai_scored"] = False

    return _sort_candidates(candidates, "ai_score"), model_err


def score_candidates_batch(
    query: str,
    candidates: list[dict[str, Any]],
    *,
    cfg: dict,
    model_override: str | None = None,
) -> dict[str, Any]:
    """按需对已检索结果集进行 AI 初筛评分与中文推荐理由生成。"""
    work = [dict(c) for c in candidates]
    ranked, err = _score_candidates(query, work, cfg=cfg, model_override=model_override, top_n=24)
    scores = {
        c["source_id"]: {
            "score": c["score"],
            "reason": c["reason"],
            "ai_scored": bool(c.get("ai_scored")),
        }
        for c in ranked
    }
    out: dict[str, Any] = {"ok": err is None, "scores": scores, "scored_count": sum(1 for v in scores.values() if v["ai_scored"])}
    if err is not None:
        out["model_error"] = {
            "code": err.code,
            "model": err.model,
            "message": err.user_message,
            "raw_error": err.raw_error,
            "fallback_models": _fallback_models(cfg, err.model),
        }
    return out


def _build_deduped_candidates(
    source_papers: dict[str, list[Paper]],
    enabled_sources: list[str],
    *,
    lib: Library,
    project_pids: set[str],
    oa_only: bool,
    sort: str,
    max_total: int,
) -> list[dict[str, Any]]:
    """跨源去重并合并元数据（保留最高引用数、venue、PDF 链接并集与多源 RRF 相关度分）。"""
    merged_by_key: dict[str, Paper] = {}
    matched_sources: dict[str, list[str]] = {}
    rrf_scores: dict[str, float] = {}
    key_order: list[str] = []

    for src_name in enabled_sources:
        papers = source_papers.get(src_name, [])
        for rank_idx, p in enumerate(papers):
            if oa_only and not p.pdf_urls:
                continue
            dkey = f"doi:{p.doi.lower()}" if p.doi else f"t:{normalize_title(p.title)}"
            if not dkey or dkey == "t:":
                continue
            rank_contrib = 1.0 / (20.0 + rank_idx)
            if dkey not in merged_by_key:
                merged_by_key[dkey] = p
                matched_sources[dkey] = [src_name]
                rrf_scores[dkey] = rank_contrib
                key_order.append(dkey)
            else:
                merged_by_key[dkey] = merge_papers(merged_by_key[dkey], p)
                if src_name not in matched_sources[dkey]:
                    matched_sources[dkey].append(src_name)
                rrf_scores[dkey] += rank_contrib

    now_yr = datetime.now(UTC).year
    rows: list[dict[str, Any]] = []
    for dkey in key_order:
        p = merged_by_key[dkey]
        dup_id = lib.find_duplicate(p)
        rep_id = dup_id or p.source_id
        hot_score, velocity = _compute_hot_metrics(p, current_year=now_yr)
        rows.append({
            **deps.paper_to_dict(p),
            "abstract": p.abstract,
            "matched_sources": matched_sources[dkey],
            "hot_score": hot_score,
            "citation_velocity": velocity,
            "duplicate_of": dup_id,
            "in_project": rep_id in project_pids,
            "score": 0,
            "reason": "",
            "ai_scored": False,
            "_rrf_score": round(rrf_scores[dkey], 5),
        })

    sorted_rows = _sort_candidates(rows, sort)
    return sorted_rows[:max_total]


def stream_discovery_agent(
    query: str,
    *,
    lib: Library,
    cfg: dict,
    project_id: str | None = None,
    sources: list[str] | None = None,
    year_from: int | None = None,
    year_to: int | None = None,
    author: str | None = None,
    field: str = "all",
    sort: DiscoverSort = "relevance",
    mode: DiscoverMode = "ai",
    page: int = 1,
    max_per_source: int | None = None,
    max_total: int | None = None,
    oa_only: bool = False,
    model_override: str | None = None,
) -> Iterator[dict[str, Any]]:
    """流式多源文献检索（关键词检索 / AI 检索）：
    - 实时推送每源状态与增量合并结果（`candidates_batch`）；
    - 关键词模式免 LLM 阻塞，支持大结果集、排序与分页（page/offset）；
    - AI 模式支持中英混合检索，先返回多源结果再补充相关性评分与推荐理由。
    """
    t0 = time.monotonic()
    page_num = max(1, int(page))
    eff_per_source = max(
        1,
        min(
            100,
            int(max_per_source if max_per_source is not None else (25 if mode == "fast" else 15)),
        ),
    )
    eff_max_total = max(25, min(300, int(max_total if max_total is not None else (180 if mode == "fast" else 100))))
    offset = (page_num - 1) * eff_per_source

    if sources:
        enabled_sources = [s for s in sources if s in SOURCE_MODULES]
    else:
        enabled_sources = [s for s in SOURCE_MODULES if _is_source_enabled(cfg, s)]
    if not enabled_sources:
        enabled_sources = [s for s in ("openalex", "semanticscholar", "crossref", "dblp", "arxiv") if s in SOURCE_MODULES]
    proxy = cfg.get("proxy", "") or ""
    has_cjk = bool(_CJK_RE.search(query))

    queries = [query.strip()]
    focus = query.strip()
    eff_year_from = year_from
    reported_model_err = False

    # 1) AI 模式：拆解多组检索式（如原查询含中文，保留中文原词以兼顾中文文献）
    if mode == "ai" and page_num == 1:
        yield {
            "type": "step_start",
            "step_id": "decompose",
            "label": "正在生成检索式…",
        }
        t_dec = time.monotonic()
        plan, dec_err = _decompose_queries(query, cfg=cfg, model_override=model_override)
        queries = plan["queries"]
        if has_cjk and query.strip() not in queries:
            queries = [*queries, query.strip()]
        eff_year_from = year_from or plan.get("year_from")
        focus = plan.get("focus", query)
        if dec_err is not None:
            reported_model_err = True
            yield {
                "type": "model_error",
                "code": dec_err.code,
                "model": dec_err.model,
                "message": dec_err.user_message,
                "raw_error": dec_err.raw_error,
                "fallback_models": _fallback_models(cfg, dec_err.model),
                "non_fatal": True,
            }
        yield {
            "type": "step_end",
            "step_id": "decompose",
            "status": "degraded" if dec_err else "ok",
            "label": (
                f"模型 `{dec_err.model}` 暂不可用，已使用原检索词继续检索"
                if dec_err
                else f"已生成 {len(queries)} 组检索式"
            ),
            "duration_ms": int((time.monotonic() - t_dec) * 1000),
            "queries": queries,
            "focus": focus,
        }

    # 2) 并发检索多源，每完成一源立刻增量推送合并后的结果列表
    project_pids: set[str] = set()
    if project_id:
        pstore = ProjectStore(lib.db_path)
        try:
            project_pids = set(pstore.project_paper_ids(project_id))
        finally:
            pstore.close()

    yield {
        "type": "step_start",
        "step_id": "search",
        "label": f"正在检索 {len(enabled_sources)} 个数据源…",
    }

    ev_q: queue.Queue[dict[str, Any]] = queue.Queue()
    source_papers: dict[str, list[Paper]] = {s: [] for s in enabled_sources}
    source_status: dict[str, dict[str, Any]] = {}
    lock = threading.Lock()
    api_sort = sort if sort in ("relevance", "citations", "hot", "newest") else "relevance"

    def _run_source(src_name: str) -> None:
        s0 = time.monotonic()
        meta = SOURCE_META.get(src_name, {})
        meta_label = meta.get("label", src_name)
        ev_q.put({
            "type": "source_status",
            "source": src_name,
            "label": meta_label,
            "status": "searching",
            "detail": "并发检索中…",
            "hits": 0,
        })
        email = _source_opt(cfg, src_name, "email")
        api_key = _source_opt(cfg, src_name, "api_key")
        collected: list[Paper] = []
        last_err = ""
        retried = False

        # 选择该源实际发送的检索词：英文源在 AI 模式跳过纯中文子串；arXiv 合并 OR 查询避免限流
        if mode == "fast":
            query_batch: list[str | list[str]] = [query.strip()]
        else:
            en_queries = [q for q in queries if not _CJK_RE.search(q)] or queries[:2]
            if src_name == "arxiv":
                query_batch = [en_queries[:2] if len(en_queries) > 1 else en_queries[0]]
            elif meta.get("supports_cjk") and has_cjk:
                # 中英双语源同时查英文主检索式 + 中文原词
                cjk_q = query.strip()
                selected_qs = en_queries[:2]
                if cjk_q not in selected_qs:
                    selected_qs = [*selected_qs[:1], cjk_q]
                query_batch = list(selected_qs)
            else:
                query_batch = list(en_queries[:2])

        per_call_max = eff_per_source if len(query_batch) == 1 else max(8, eff_per_source // len(query_batch))

        for q_item in query_batch:
            res = search_source_tool(
                src_name,
                query=q_item,
                max_results=per_call_max,
                year_from=eff_year_from,
                year_to=year_to,
                author=author,
                field=field,
                sort=api_sort,
                proxy=proxy,
                email=email,
                api_key=api_key,
                oa_only=oa_only,
                offset=offset,
            )
            if res.status == "retryable_error":
                retried = True
                ev_q.put({
                    "type": "source_status",
                    "source": src_name,
                    "label": meta_label,
                    "status": "retrying",
                    "detail": "触发限流（429），退避重试中…",
                    "hits": len(collected),
                })
                time.sleep(1.5)
                res = search_source_tool(
                    src_name,
                    query=q_item,
                    max_results=per_call_max,
                    year_from=eff_year_from,
                    year_to=year_to,
                    author=author,
                    field=field,
                    sort=api_sort,
                    proxy=proxy,
                    email=email,
                    api_key=api_key,
                    oa_only=oa_only,
                    offset=offset,
                )
            if res.ok and res.data:
                valid, _issues = filter_valid_papers(res.data)
                collected.extend(valid)
            elif not res.ok:
                last_err = res.error or "源暂不可达"

        ms = int((time.monotonic() - s0) * 1000)
        if collected:
            st = {
                "source": src_name,
                "label": meta_label,
                "status": "ok",
                "retried": retried,
                "hits": len(collected),
                "duration_ms": ms,
                "detail": f"返回 {len(collected)} 篇" + ("（重试恢复）" if retried else ""),
            }
        elif last_err:
            st = {
                "source": src_name,
                "label": meta_label,
                "status": "degraded",
                "retried": retried,
                "hits": 0,
                "duration_ms": ms,
                "detail": last_err[:120],
            }
        else:
            st = {
                "source": src_name,
                "label": meta_label,
                "status": "ok",
                "retried": retried,
                "hits": 0,
                "duration_ms": ms,
                "detail": "无直接命中",
            }
        with lock:
            source_papers[src_name] = collected
            source_status[src_name] = st
        ev_q.put({"type": "source_status", **st})
        if collected:
            ev_q.put({"type": "_source_done", "source": src_name})

    t_search = time.monotonic()
    with ThreadPoolExecutor(max_workers=min(8, max(1, len(enabled_sources)))) as pool:
        futs = [pool.submit(_run_source, s) for s in enabled_sources]
        while any(not f.done() for f in futs) or not ev_q.empty():
            try:
                msg = ev_q.get(timeout=0.12)
            except queue.Empty:
                continue
            if msg.get("type") == "_source_done":
                with lock:
                    snap_papers = {k: list(v) for k, v in source_papers.items()}
                partial = _build_deduped_candidates(
                    snap_papers,
                    enabled_sources,
                    lib=lib,
                    project_pids=project_pids,
                    oa_only=oa_only,
                    sort=sort,
                    max_total=eff_max_total,
                )
                yield {
                    "type": "candidates_batch",
                    "source": msg.get("source"),
                    "candidates": _strip_internal(partial),
                    "total_hits": len(partial),
                }
            else:
                yield msg

    deduped = _build_deduped_candidates(
        source_papers,
        enabled_sources,
        lib=lib,
        project_pids=project_pids,
        oa_only=oa_only,
        sort=sort,
        max_total=eff_max_total,
    )

    ok_sources = sum(1 for s in source_status.values() if s["status"] == "ok")
    degraded_sources = [s["label"] for s in source_status.values() if s["status"] == "degraded"]
    has_more = any(int(s.get("hits") or 0) >= max(5, int(eff_per_source * 0.7)) for s in source_status.values())
    search_summary = f"共获取去重候选 {len(deduped)} 篇（{ok_sources}/{len(enabled_sources)} 源正常）"
    if degraded_sources:
        search_summary += f"；{'、'.join(degraded_sources)} 暂不可用已跳过"

    yield {
        "type": "step_end",
        "step_id": "search",
        "status": "degraded" if (degraded_sources and not deduped) else "ok",
        "label": search_summary,
        "duration_ms": int((time.monotonic() - t_search) * 1000),
        "source_status": source_status,
    }

    # 3) 仅 AI 模式在首页自动执行相关性评分并补充推荐理由；关键词模式直接完成
    final_candidates = deduped
    if mode == "ai" and page_num == 1 and deduped:
        score_n = min(len(deduped), 24)
        yield {
            "type": "step_start",
            "step_id": "score",
            "label": f"正在使用 AI 为前 {score_n} 篇生成相关性评分…",
        }
        t_score = time.monotonic()
        final_candidates, score_err = _score_candidates(
            query, deduped, cfg=cfg, model_override=model_override, top_n=score_n
        )
        if score_err is not None and not reported_model_err:
            yield {
                "type": "model_error",
                "code": score_err.code,
                "model": score_err.model,
                "message": score_err.user_message,
                "raw_error": score_err.raw_error,
                "fallback_models": _fallback_models(cfg, score_err.model),
                "non_fatal": True,
            }
        yield {
            "type": "step_end",
            "step_id": "score",
            "status": "degraded" if score_err else "ok",
            "label": (
                f"模型不可用，已按引用与热度排序（共 {len(final_candidates)} 篇）"
                if score_err
                else f"已完成前 {score_n} 篇的 AI 评分"
            ),
            "duration_ms": int((time.monotonic() - t_score) * 1000),
        }

    yield {
        "type": "done",
        "mode": mode,
        "page": page_num,
        "has_more": has_more,
        "queries": queries,
        "focus": focus,
        "source_status": source_status,
        "candidates": _strip_internal(final_candidates),
        "total_hits": len(final_candidates),
        "elapsed_ms": int((time.monotonic() - t0) * 1000),
    }


def run_discovery_sync(
    query: str,
    *,
    lib: Library,
    cfg: dict,
    project_id: str | None = None,
    year_from: int | None = None,
    max_per_source: int = 8,
    model_override: str | None = None,
) -> dict[str, Any]:
    """同步包装（供对话内 Agent 工具 discover_external_papers 调用）。"""
    final: dict[str, Any] = {"queries": [query], "source_status": {}, "candidates": [], "total_hits": 0}
    for ev in stream_discovery_agent(
        query,
        lib=lib,
        cfg=cfg,
        project_id=project_id,
        year_from=year_from,
        max_per_source=max_per_source,
        max_total=30,
        mode="ai",
        model_override=model_override,
    ):
        if ev.get("type") == "done":
            final = ev
    return final

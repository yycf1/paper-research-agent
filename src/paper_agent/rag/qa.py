"""问答链：多轮查询改写 → 混合召回 → 重排序 → 带原文证据回答。

设计对应 PLAN §9 M3：
- 出处标注 [编号]（论文标题 + 章节 + 页码），编号与检索块一一对应；
- 提供的片段不足以回答时，明确回答「论文库中的内容未提及」，禁止编造；
- 多轮 REPL 靠 history（近几轮问答）维持语境，检索始终按当前问题执行。
"""

from __future__ import annotations

import logging
import re
import time

from paper_agent import paths
from paper_agent.config import load_config
from paper_agent.download import safe_dirname
from paper_agent import library
from paper_agent.llm import chat
from paper_agent.rag.citations import check_citations
from paper_agent.rag.embedder import embed
from paper_agent.rag.hybrid import bm25, fuse
from paper_agent.rag.reranker import rerank
from paper_agent.rag.scope import check_hits, query_scope
from paper_agent.rag.tracing import capture_stage, hit_record
from paper_agent.rag.vectorstore import Hit, VectorStore
from paper_agent.services.versions import digest, model_identity
from paper_agent.observability import (CallLedger, current_ledger, task_observation,
                                       observed_call, call_stage, normalize_usage)

MAX_HISTORY_TURNS = 3

_PROMPT = """你是论文阅读助手。只依据下方片段回答问题，并遵守：
1. 关键结论处用 [编号] 标注出处（编号对应片段序号）；
2. 若片段不足以回答问题，以「现有片段不足」开头说明缺少什么，不要编造或断言全文未提及；
3. 回答简洁，用中文。
4. 必须核对全部片段；直接证据可能出现在后面的片段、英文表格或正文中。只要有明确证据，就提取回答并引用该片段；不要因为第一个片段没写就拒答。
5. 片段可能来自论文原文，也可能来自我自己的阅读笔记。引用笔记时请说明这是「我的笔记里的理解」，不要当成论文的原文结论。

片段：
{context}

问题：{question}"""


class Retriever:
    """共享检索入口；关闭 hybrid 可运行纯向量基线。"""

    def __init__(self, store: VectorStore, embed_fn=embed, *, cfg: dict | None = None, rerank_fn=rerank):
        self.store = store
        self.embed_fn = embed_fn
        self.cfg = cfg if cfg is not None else load_config()
        self.rerank_fn = rerank_fn
        self.notes: list[str] = []

    def retrieve(self, query: str, *, k: int = 5, paper_id: str | None = None,
                 paper_ids: list[str] | None = None,
                 trace: dict | None = None) -> list[Hit]:
        scope = query_scope(paper_id, paper_ids)
        self.notes = []
        note_hits: list[Hit] = []
        # Exclude tombstones before either retrieval branch or version validation.
        visible = library.visible_paper_ids(
            paths.data_dir(self.cfg) / "library.db",
            scope.get("paper_ids") or ([paper_id] if paper_id else None),
        )
        if visible is not None:
            if not visible:
                return []
            scope = {"paper_ids": visible}
        started = time.perf_counter()
        options = self.cfg.get("retrieval", {})
        hybrid = options.get("hybrid", True) and callable(getattr(self.store, "all_hits", None))
        mode = options.get("mode") or ("hybrid" if hybrid else "vector")
        if mode not in {"vector", "bm25", "hybrid"}:
            raise ValueError(f"Unsupported retrieval mode: {mode}")
        if mode != "bm25" and callable(getattr(self.store, "embedding_state", None)):
            state = self.store.embedding_state(digest(model_identity(self.cfg, "embedding")), **scope)
            if state == "mismatch":
                raise RuntimeError("当前嵌入配置与所选索引版本不一致，请重新索引；维度变化需使用新的向量目录")
            if state == "legacy":
                self.notes.append("部分索引尚未登记嵌入版本，建议重新索引后核对结果。")
        depth = max(k, int(options.get("candidate_k", 20))) if mode != "vector" else k
        if trace is not None:
            trace.clear()
            trace.update(query=query, paper_id=paper_id, mode=mode, requested_k=k, candidate_k=depth,
                         stages={s: [] for s in ("dense", "sparse", "fused", "reranked", "final")},
                         stage_status={s: "not_run" for s in ("dense", "sparse", "fused", "reranked", "final")},
                         timings_ms={}, notes=[], errors={})
            if paper_ids is not None:
                trace["paper_ids"] = scope["paper_ids"]
        if not query.strip() or k < 1:
            return []
        expand_bilingual = bool(options.get("bilingual_expansion", True))
        use_bm25_cache = bool(options.get("bm25_cache", True))
        use_bm25_title = bool(options.get("bm25_title_boost", True))
        sparse = []
        if mode in {"bm25", "hybrid"}:
            stage_started = time.perf_counter()
            if use_bm25_cache and callable(getattr(self.store, "bm25_search", None)):
                sparse = self.store.bm25_search(
                    query, k=depth, expand_bilingual=expand_bilingual, use_title=use_bm25_title, **scope
                )
                check_hits(sparse, scope)
            else:
                corpus = self.store.all_hits(**scope)
                check_hits(corpus, scope)
                sparse = bm25(query, corpus, depth, expand_bilingual=expand_bilingual, use_title=use_bm25_title)
            capture_stage(trace, "sparse", sparse, started=stage_started)
        dense = []
        if mode != "bm25":
            stage_started = time.perf_counter()
            try:
                with call_stage("retrieval.embedding"):
                    vector = self.embed_fn([query])[0]
                dense = self.store.query(vector, k=depth, **scope)
                check_hits(dense, scope)
                capture_stage(trace, "dense", dense, started=stage_started)
            except Exception as exc:
                capture_stage(trace, "dense", [], status="error", started=stage_started)
                if trace is not None:
                    trace["errors"]["dense"] = type(exc).__name__
                if not sparse:
                    # 双路都拿不到候选：把底层异常（如嵌入 401）转成可读的
                    # RuntimeError，路由层映射为 503；跨语言提问 BM25 常零重合，
                    # 裸抛原始异常会是不可理解的 500。
                    raise RuntimeError(
                        f"向量检索不可用（{type(exc).__name__}: {exc}），"
                        "且关键词检索没有结果，无法生成引用回答；"
                        "请检查嵌入服务配置，或改用与文献语言一致的提问。") from exc
                self.notes.append("向量检索不可用，本次降级为 BM25 关键词检索。")
        if mode == "hybrid":
            stage_started = time.perf_counter()
            hits = fuse(dense, sparse, note_hits, k=depth)
            capture_stage(trace, "fused", hits, started=stage_started)
        else:
            hits = sparse if mode == "bm25" else dense
            # 纯向量 / 纯 BM25 模式下笔记仍按关键词命中，用 RRF 与主路合并，
            # 不为了笔记把整个检索模式改掉
            if note_hits:
                hits = fuse(hits, note_hits, k=depth)
        rcfg = self.cfg.get("reranker", {})
        if mode == "hybrid" and rcfg.get("enabled", False) and hits:
            stage_started = time.perf_counter()
            try:
                with call_stage("retrieval.rerank"):
                    hits = self.rerank_fn(query, hits, rcfg, k=k)
                capture_stage(trace, "reranked", hits, started=stage_started)
            except Exception as exc:
                capture_stage(trace, "reranked", [], status="error", started=stage_started)
                if trace is not None:
                    trace["errors"]["reranked"] = type(exc).__name__
                self.notes.append("重排序服务不可用，本次使用召回融合排序。")
                logging.getLogger(__name__).warning("Reranker fallback: %s", type(exc).__name__)
        check_hits(hits, scope)
        self.check_sources(hits)
        capture_stage(trace, "final", hits[:k])
        if trace is not None:
            trace["notes"] = list(self.notes)
            trace["timings_ms"]["total"] = round((time.perf_counter() - started) * 1000, 3)
        return hits[:k]

    def check_sources(self, hits: list[Hit]) -> None:
        checked = {}
        for hit in hits:
            embedding_signature = getattr(hit, "embedding_fingerprint", "")
            if (embedding_signature and self.cfg.get("retrieval", {}).get("mode") != "bm25"
                    and embedding_signature != digest(model_identity(self.cfg, "embedding"))):
                raise RuntimeError("检索块的嵌入版本与当前配置不一致，请重新索引")
            signature = getattr(hit, "source_sha256", "")
            if not signature or getattr(hit, "mode", "") != "fulltext":
                continue
            if hit.paper_id not in checked:
                path = paths.parsed_dir(self.cfg) / safe_dirname(hit.paper_id) / "full_text.md"
                checked[hit.paper_id] = digest(path.read_text(encoding="utf-8")) if path.exists() else None
            if checked[hit.paper_id] != signature:
                raise RuntimeError("检索索引与当前解析文本不一致，请重新处理或索引所选论文")


def build_context(hits: list[Hit]) -> str:
    """检索命中 → 带编号的上下文块。"""
    blocks = []
    for i, h in enumerate(hits, start=1):
        if getattr(h, "mode", "") == "note":
            origin = f"我的笔记《{h.title}》"
        else:
            origin = f"论文《{h.title}》· {h.section}"
            if h.page:
                origin += f" · 第{h.page}页"
        blocks.append(f"[{i}] {origin}\n{h.text}")
    return "\n\n".join(blocks)


def sources_from_hits(hits: list[Hit]) -> list[dict]:
    """检索命中 → 出处列表，编号与答案中的 [n] 引用对齐。

    答案里的 [n] 指片段序号；同一章节的多个片段合并为一条出处，
    n 收集该章节全部片段号（如 [1][3]）——否则正文引用与出处清单对不上。

    kind 区分来源：paper=论文原文，note=我的笔记。答案引用个人笔记时，
    前端要能标明这是用户自己的理解，不是论文里的结论。
    """
    grouped: dict[str, dict] = {}
    order: list[str] = []
    for i, h in enumerate(hits, start=1):
        key = f"{h.paper_id}:{h.section}"
        if key not in grouped:
            grouped[key] = {
                "n": [i],
                "paper_id": h.paper_id,
                "title": h.title,
                "section": h.section,
                "page": h.page,
                "kind": "note" if getattr(h, "mode", "") == "note" else "paper",
                "chunks": [],
            }
            order.append(key)
        else:
            grouped[key]["n"].append(i)
        grouped[key]["chunks"].append({"n": i, "chunk_id": h.chunk_id,
                                       "page": h.page, "text": h.text})
    return [grouped[k] for k in order]


def _reader_context(question: str, hits: list[Hit], store, scope: dict, k: int) -> list[Hit]:
    """Broad questions may score poorly against individual English paragraphs."""
    if not callable(getattr(store, "all_hits", None)):
        return hits
    corpus = store.all_hits(**scope)
    check_hits(corpus, scope)
    sections = [r"abstract|摘要", r"introduction|引言|绪论", r"conclusion|discussion|结论|讨论"]
    if re.search(r"方法|步骤|算法|架构|method|approach", question, re.I):
        sections.insert(0, r"method|approach|framework|方法|框架")
    if re.search(r"实验|结果|指标|评价|数据集|评估|result|experiment", question, re.I):
        sections.insert(0, r"result|experiment|evaluation|实验|结果|评估")
    if re.search(r"局限|不足|限制|证据|limitation", question, re.I):
        sections.insert(0, r"limitation|discussion|局限|讨论")
    papers = [h for h in corpus if h.mode != "note" and h.text.strip()]
    # Reserve space for the query-specific hits, even if the reranker was unsure.
    selected = {}
    for pattern in sections:
        match = next((h for h in papers if re.search(pattern, h.section, re.I)), None)
        if match:
            selected.setdefault(match.chunk_id or match.text, match)
    for h in hits or papers:
        selected.setdefault(h.chunk_id or h.text, h)
    return list(selected.values())[:k]


def _answer_question(
    question: str,
    *,
    retriever: Retriever,
    history: list[tuple[str, str]] | None = None,
    k: int = 8,
    paper_id: str | None = None,
    paper_ids: list[str] | None = None,
    chat_fn=chat,
    hits: list[Hit] | None = None,
    trace: dict | None = None,
    reader: bool = False,
) -> tuple[str, list[Hit]]:
    """回答一个问题，返回 (答案文本, 使用的检索命中)。

    hits 可外部传入（评测时检索与判定共用一次结果）；history 为近几轮
    (问题, 回答)，用于 REPL 里的指代消解。k 默认 8：块均约 600 token，
    8 块 ≈ 5k token 上下文，实测关键事实多排在 6~8 位，5 块容易漏。
    """
    scope = query_scope(paper_id, paper_ids)
    requested_trace = trace is not None
    # Keep phases observable even when a caller does not request a detailed QA trace.
    trace = trace if trace is not None else {}
    if trace is not None:
        trace.update(question=question, retrieval_query=question, rewrite="not_run", calls=[])
        original_chat = chat_fn

        def chat_fn(messages, **kwargs):
            started = time.perf_counter()
            call = {"phase": trace.get("phase", "answer")}
            trace["calls"].append(call)
            try:
                with call_stage("qa." + call["phase"]):
                    reply, usage = observed_call(lambda: original_chat(messages, **kwargs),
                                                 fallback=True, usage_of=lambda r: r[1])
                normalized = normalize_usage(usage)
                call["usage"] = {key + "_tokens" if key != "total" else "total_tokens": value
                                 for key, value in normalized.items()}
                call["status"] = "ok"
                return reply, usage
            except Exception as exc:
                call.update(status="error", error_type=type(exc).__name__)
                raise
            finally:
                call["elapsed_ms"] = round((time.perf_counter() - started) * 1000, 3)

    def finish(answer, used, status):
        if trace is not None:
            trace.update(answer=answer, answer_status=status, context=[hit_record(h) for h in used])
            trace.pop("phase", None)
        return answer, used

    if hits is None:
        query = question
        if history and callable(getattr(retriever.store, "all_hits", None)):
            # 仅改写检索查询，最终回答始终使用用户原问题与原会话。
            try:
                if trace is not None:
                    trace["phase"] = "rewrite"
                rewritten, _ = chat_fn([{"role": "user", "content": (
                    "将最后的问题改写为独立的文献检索查询，消解它/该方法等指代。"
                    "保留论文名、方法名与限制条件，不回答、不增加事实，只输出查询。\n"
                    + "\n".join(f"问：{q}\n答：{a[:1200]}" for q, a in history[-3:])
                    + f"\n最后的问题：{question}"
                )}], max_tokens=256, temperature=0.0)
                if rewritten.strip():
                    query = rewritten.strip()[:1000]
                if trace is not None:
                    trace["rewrite"] = "applied" if rewritten.strip() else "empty_fallback"
            except Exception:
                query = question
                if trace is not None:
                    trace["rewrite"] = "error_fallback"
        if not requested_trace:
            hits = retriever.retrieve(query, k=k, **scope)
        else:
            trace["retrieval_query"] = query
            hits = retriever.retrieve(query, k=k, **scope, trace=trace.setdefault("retrieval", {}))
    check_hits(hits, scope)
    threshold = retriever.cfg.get("retrieval", {}).get("min_rerank_score", 0.1)
    weak = bool(hits) and all(h.relevance_score is not None and h.relevance_score < threshold for h in hits)
    if reader:
        if len(scope.get("paper_ids", [])) != 1 or any(h.mode == "note" for h in hits):
            raise RuntimeError("阅读页仅可使用当前论文的原文")
        if weak or not hits:
            hits = _reader_context(question, hits, retriever.store, scope, k)
            trace["reader_context"] = "section_review"
    if callable(getattr(retriever, "check_sources", None)):
        retriever.check_sources(hits)
    if not hits:
        count = getattr(retriever.store, "count", None)
        if callable(count) and count() == 0:
            return finish("向量库还没有内容：请先运行 `pa index` 建立索引。", [], "empty_index")
        if (paper_id is not None or paper_ids is not None) and callable(getattr(retriever.store, "all_hits", None)):
            scoped = retriever.store.all_hits(**scope)
            check_hits(scoped, scope)
            if not scoped:
                return finish("所选论文尚无可检索的索引块，请先处理或索引这些论文。", [], "scope_unindexed")
        return finish("本次查询未召回相关片段；可调整关键词或检查资料范围，不能据此判断原文没有答案。", [], "no_hits")
    if weak and not reader:
        return finish("论文库中的内容未提及：检索到的证据相关性不足，无法可靠回答。", [], "low_evidence")
    messages: list[dict] = []
    for prev_q, prev_a in (history or [])[-MAX_HISTORY_TURNS:]:
        messages.append({"role": "user", "content": prev_q})
        messages.append({"role": "assistant", "content": prev_a})
    messages.append(
        {"role": "user", "content": _PROMPT.format(context=build_context(hits), question=question)}
    )
    if trace is not None:
        trace["phase"] = "answer"
    answer, _usage = chat_fn(messages, max_tokens=2048, temperature=0.2)
    if not answer.strip():
        # GLM 混合推理模型：思考 tokens 可能吃光 max_tokens 导致空回复，
        # 禁用思考按同参数重问一次（正常路径零额外开销）
        trace["phase"] = "empty_retry"
        answer, _usage = chat_fn(messages, max_tokens=2048, temperature=0.2, thinking=False)
    elif ("未提及" in answer or answer.startswith("现有片段不足")) and any((h.relevance_score or 0) >= 0.35 for h in hits):
        # 高相关证据仍被模型拒答时，仅复核一次；绝不将拒答直接改写成肯定答案。
        review = messages + [{"role": "assistant", "content": answer}, {"role": "user", "content": (
            "请重新核对上方全部编号片段中的直接证据（包括英文正文与表格）。"
            "如果能够回答原问题，给出简短答案和准确引用；若确实没有证据，仍回答未提及。"
        )}]
        try:
            trace["phase"] = "evidence_review"
            reviewed, _usage = chat_fn(review, max_tokens=2048, temperature=0.0, thinking=True)
            if reviewed.strip():
                answer = reviewed
        except Exception:
            pass  # 复核失败保留安全拒答，不把可用回复升级为服务错误
    answer = answer.strip()
    if not answer:
        return finish("模型未返回有效回答，请重试。", hits, "empty_response")
    checks = []
    check = check_citations(answer, len(hits))
    checks.append({"answer": answer, "check": check})
    if check["status"] == "failed":
        # One bounded repair using exactly the same evidence. Never invent a replacement number.
        repair_messages = messages + [{"role": "assistant", "content": answer}, {"role": "user", "content": (
            f"引用结构校验失败：{check}。仅可引用上方 1~{len(hits)} 号片段。"
            "请依据相同片段重新回答，关键结论标注 [编号]；不要机械替换编号。"
            "证据不足则以「论文库中的内容未提及」开头说明限制。只返回修正后的答案。"
        )}]
        try:
            if trace is not None:
                trace["phase"] = "citation_repair"
            repaired, _usage = chat_fn(repair_messages, max_tokens=2048, temperature=0.0)
            if repaired.strip():
                answer = repaired.strip()
                check = check_citations(answer, len(hits))
                checks.append({"answer": answer, "check": check})
        except Exception:
            pass
    if trace is not None:
        trace.update(citation_check=check, citation_attempts=checks)
    if check["status"] == "failed":
        return finish("回答引用校验未通过，暂不能提供可追溯的答案；请查看检索片段或重试。", hits, "citation_invalid")
    if retriever.notes:
        answer += "\n\n> " + " ".join(retriever.notes)
    return finish(answer, hits, "refused" if check["refusal_prefix"] else "generated")


def answer_question(question: str, *, retriever: Retriever, history=None, k=8,
                    paper_id=None, paper_ids=None, chat_fn=chat, hits=None, trace=None, reader=False):
    """Account standalone QA too; nested Agent QA shares the parent task ledger."""
    if current_ledger() is not None:
        return _answer_question(question, retriever=retriever, history=history, k=k,
                                paper_id=paper_id, paper_ids=paper_ids, chat_fn=chat_fn,
                                hits=hits, trace=trace, reader=reader)
    ledger = CallLedger()
    with task_observation(ledger, getattr(retriever, 'cfg', None)):
        try:
            return _answer_question(question, retriever=retriever, history=history, k=k,
                                    paper_id=paper_id, paper_ids=paper_ids, chat_fn=chat_fn,
                                    hits=hits, trace=trace, reader=reader)
        finally:
            if trace is not None:
                trace['telemetry'] = ledger.summary()

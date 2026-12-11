"""库浏览与论文 CRUD：/status、/papers、/tags、论文详情、字段证据、删除与清理。"""

from __future__ import annotations

import json

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, Field

from paper_agent import __version__, paths
from paper_agent.download import safe_dirname
from paper_agent.extraction.evidence import FactReview
from paper_agent.pricing import estimate_paper
from paper_agent.server import deps
from paper_agent.services.facts import load_bound_fields, save_fact_review
from paper_agent.services.library_ops import CleanupPending
from paper_agent.services.locks import paper_lock

router = APIRouter()


@router.get("/status")
def api_status() -> dict:
    cfg = deps.load_config()
    lib = paths.library(cfg)
    try:
        counts = lib.counts()
        # 「待手动补充」是跨状态的派生口径（无 OA 线索 + 重试穷尽/来源拒绝），
        # 只在 discovered/download_failed 里找，规模为个人库量级
        needs_manual = sum(
            1 for rec in lib.list(status="discovered") + lib.list(status="download_failed")
            if deps.needs_manual_supplement(rec)[0]
        )
    finally:
        lib.close()
    chunks = 0
    askable = 0
    try:
        store = deps.VectorStore(paths.vector_dir(cfg))
        chunks = store.count()
        # 有向量块 = 能在研究助手里被检索引用，与生命周期 status 是两回事
        modes = store.paper_modes() if callable(getattr(store, "paper_modes", None)) else {}
        askable = len(modes)
    except Exception:
        pass  # 向量库未初始化（首次使用）不视为错误
    return {
        "total": sum(counts.values()),
        "counts": counts,
        "vector_chunks": chunks,
        "askable": askable,
        "needs_manual": needs_manual,
        "version": __version__,
    }


@router.get("/papers")
def api_papers(
    status: str | None = Query(None, description="按状态过滤"),
    tag: str | None = Query(None, description="按分组标签过滤"),
    untagged: bool = Query(False, description="只看未分组论文"),
    needs_manual: bool | None = Query(None, description="只看（或排除）需手动补充全文的论文"),
    q: str | None = Query(None, description="标题/作者/DOI 模糊匹配"),
    limit: int = Query(50, ge=1, le=200),
    offset: int = Query(0, ge=0),
    lib=Depends(deps.open_lib),
) -> dict:
    records = lib.list(status=status, tag=tag)
    if untagged:
        records = [r for r in records if not r.tag]
    if needs_manual is not None:
        records = [r for r in records if deps.needs_manual_supplement(r)[0] == needs_manual]
    if q:
        needle = q.lower()
        records = [
            r for r in records
            if needle in r.paper.title.lower()
            or needle in (r.paper.doi or "").lower()
            or any(needle in a.lower() for a in r.paper.authors)
        ]
    page = [deps.record_to_dict(r) for r in records[offset: offset + limit]]
    # 顺带标注真实索引状态：前端据此判断「能否查原文证据」。
    # 不能只看生命周期 status —— parsed 表示文本已提取，未必建过索引，
    # 反之亦然（分析产物过期会回落成 parsed，但索引仍然可用）。
    try:
        store = deps.VectorStore(paths.vector_dir(deps.load_config()))
        modes = store.paper_modes() if callable(getattr(store, "paper_modes", None)) else {}
    except Exception:  # 向量库不可用不应拖垮列表
        modes = {}
    for item in page:
        mode = modes.get(item["source_id"])
        item["index_mode"] = mode
        item["has_index"] = bool(mode)
    return {
        "total": len(records),
        "papers": page,
    }


@router.get("/tags")
def api_tags(lib=Depends(deps.open_lib)) -> dict:
    """分组列表（含主动创建的空分组）→ [{name, count}]，外加数据源统计与未分组数量。"""
    by_source: dict[str, int] = {}
    untagged = 0
    for r in lib.list():
        by_source[r.paper.source] = by_source.get(r.paper.source, 0) + 1
        if not r.tag:
            untagged += 1
    return {"tags": lib.groups(), "sources": by_source, "untagged": untagged}


class TagCreate(BaseModel):
    name: str = Field(min_length=1, max_length=60)


@router.post("/tags", status_code=201)
def api_create_tag(req: TagCreate, lib=Depends(deps.open_lib)) -> dict:
    """主动创建空分组（先建组、后归类的用法）。已存在返回 409。"""
    name = req.name.strip()
    if not name:
        raise HTTPException(400, "分组名不能为空")
    if not lib.create_group(name):
        raise HTTPException(409, f"分组已存在：{name}")
    return {"name": name, "count": 0}


class TagRename(BaseModel):
    name: str = Field(min_length=1, max_length=60)


@router.patch("/tags/{name:path}")
def api_rename_tag(name: str, req: TagRename, lib=Depends(deps.open_lib)) -> dict:
    """重命名分组，组内论文标签同步更新。"""
    new_name = req.name.strip()
    if not new_name:
        raise HTTPException(400, "分组名称不能为空")
    names = {g["name"] for g in lib.groups()}
    if name not in names:
        raise HTTPException(404, f"分组不存在：{name}")
    if new_name == name:
        count = next(g["count"] for g in lib.groups() if g["name"] == name)
        return {"name": name, "count": count}
    if new_name in names:
        raise HTTPException(409, f"目标分组已存在：{new_name}")
    moved = lib.rename_group(name, new_name)
    return {"name": new_name, "count": moved}


@router.delete("/tags/{name:path}")
def api_delete_tag(name: str, lib=Depends(deps.open_lib)) -> dict:
    """删除分组：组内论文全部回到「未分组」（论文本身不删）。"""
    if name not in {g["name"] for g in lib.groups()}:
        raise HTTPException(404, f"分组不存在：{name}")
    moved = lib.delete_group(name)
    return {"ok": True, "ungrouped": moved}


@router.get("/papers/{sid}/facts")
def api_paper_facts(sid: str, lib=Depends(deps.open_lib)) -> dict:
    rec = lib.get(sid)
    if rec is None:
        raise HTTPException(404, "论文不存在")
    cfg = deps.load_config()
    store = deps.VectorStore(paths.vector_dir(cfg))
    result = load_bound_fields(sid, cfg, store.all_hits(paper_id=sid))
    return {"title": rec.paper.title, **result}


class ReviewRequest(FactReview):
    source_version: str = Field(min_length=1)


@router.post("/papers/{sid}/facts/reviews")
def api_review_fact(sid: str, req: ReviewRequest, lib=Depends(deps.open_lib)) -> dict:
    sid = deps.resolve_sid(sid, lib)
    cfg = deps.load_config()
    review = FactReview.model_validate(req.model_dump(exclude={"source_version"}))
    try:
        with paper_lock(lib, sid):
            hits = deps.VectorStore(paths.vector_dir(cfg)).all_hits(paper_id=sid)
            return save_fact_review(sid, cfg, lib, hits, review, req.source_version)
    except ValueError as exc:
        raise HTTPException(409, str(exc)) from exc


@router.get("/papers/{sid}")
def api_paper_detail(sid: str, lib=Depends(deps.open_lib)) -> dict:
    sid = deps.resolve_sid(sid, lib)  # 允许片段匹配（与 CLI 一致的容错），歧义 400
    rec = lib.get(sid)
    assert rec is not None

    cfg = deps.load_config()
    out = deps.record_to_dict(rec, with_abstract=True)

    knowledge = paths.knowledge_dir(cfg) / safe_dirname(rec.paper.source_id)
    experiment_path = knowledge / "experiment.json"
    report_path = knowledge / "report.md"
    repro_plan_path = knowledge / "repro_plan.md"
    fulltext_path = paths.parsed_dir(cfg) / safe_dirname(rec.paper.source_id) / "full_text.md"
    out["experiment"] = (
        json.loads(experiment_path.read_text(encoding="utf-8"))
        if experiment_path.exists() else None
    )
    out["report"] = (
        report_path.read_text(encoding="utf-8") if report_path.exists() else None
    )
    out["repro_plan"] = (
        repro_plan_path.read_text(encoding="utf-8") if repro_plan_path.exists() else None
    )
    out["full_text"] = (
        fulltext_path.read_text(encoding="utf-8") if fulltext_path.exists() else None
    )
    from paper_agent.rag.splitter import chunk_abstract, split_markdown
    from paper_agent.services.versions import (
        index_current,
        index_metadata,
        knowledge_current,
    )

    store = deps.VectorStore(paths.vector_dir(cfg))
    if callable(getattr(store, "all_hits", None)):
        hits = store.all_hits(paper_id=sid)
        text = out["full_text"] if out["full_text"] is not None else rec.paper.abstract
        mode = "fulltext" if out["full_text"] is not None else "abstract"
        chunks = split_markdown(text, sid, rec.paper.title) if mode == "fulltext" else chunk_abstract(sid, rec.paper.title, text)
        current = index_current(store, sid, index_metadata(text, chunks, cfg, mode))
        registered = any(getattr(h, "source_sha256", "") for h in hits)
        state = "ready" if current else "stale" if registered else "legacy" if hits else "unindexed"
        out["index_state"] = {"status": state, "chunk_count": len(hits), "mode": mode,
                              "can_ask": state in {"ready", "legacy"}}
    else:
        out["index_state"] = {"status": "unknown", "chunk_count": None, "can_ask": False}
    out["knowledge_current"] = bool(out["full_text"] and knowledge_current(knowledge, out["full_text"], cfg))
    return out


@router.get("/papers/{sid}/estimate")
def api_paper_estimate(sid: str, lib=Depends(deps.open_lib)) -> dict:
    """「一键处理」前的费用预估：分析（LLM）+ 索引（embedding）。

    只给区间量级的判断，不做精确报价——论文分段、模型输出长度都有浮动。
    没有解析文本时无法估算分析费用，明确告知「先下载解析」而不是给个假数字。
    """
    cfg = deps.load_config()
    sid = deps.resolve_sid(sid, lib)
    rec = lib.get(sid)
    if rec is None:
        raise HTTPException(404, f"论文不存在：{sid}")
    fulltext_path = paths.parsed_dir(cfg) / safe_dirname(sid) / "full_text.md"
    chars = len(fulltext_path.read_text(encoding="utf-8")) if fulltext_path.exists() else 0
    if chars == 0:
        return {
            "available": False,
            "reason": "还没有解析文本。下载并解析（都免费）之后才能估算分析与索引费用。",
            "estimate": None,
        }
    return {"available": True, "reason": "", "estimate": estimate_paper(chars, cfg)}


class PaperTagUpdate(BaseModel):
    tag: str | None = Field(None, max_length=60)


@router.patch("/papers/{sid}")
def api_set_paper_tag(sid: str, req: PaperTagUpdate, lib=Depends(deps.open_lib)) -> dict:
    """主动归类：设置/清除单篇论文分组（tag 为 null 或空串清除）。"""
    sid = deps.resolve_sid(sid, lib)
    lib.set_tag(sid, req.tag)
    rec = lib.get(sid)
    assert rec is not None
    return deps.record_to_dict(rec, with_abstract=True)


class BatchTagRequest(BaseModel):
    source_ids: list[str] = Field(min_length=1, max_length=200)
    tag: str | None = Field(None, max_length=60)


@router.post("/papers/batch-tag")
def api_batch_tag(req: BatchTagRequest, lib=Depends(deps.open_lib)) -> dict:
    """批量归类/移出分组（列表多选操作）。"""
    out = lib.set_tag_many(req.source_ids, req.tag)
    return {"updated": out["updated"], "missing": out["missing"], "tag": (req.tag or "").strip()}


@router.delete("/papers/{sid}")
def api_delete_paper(sid: str, lib=Depends(deps.open_lib)) -> dict:
    """全链删除：账本 + 向量块 + 原文/解析/知识产物。"""
    if sid not in {row["source_id"] for row in lib.pending_deletions()}:
        sid = deps.resolve_sid(sid, lib)
    try:
        ok = deps.delete_paper(sid, cfg=deps.load_config(), lib=lib)
    except CleanupPending as exc:
        from fastapi.responses import JSONResponse

        return JSONResponse(status_code=202, content={"ok": False, "removed": True, "cleanup_pending": True,
                                                     "source_id": sid, "detail": str(exc)})
    return {"ok": ok, "source_id": sid}


@router.get("/maintenance/cleanup")
def api_pending_cleanup(lib=Depends(deps.open_lib)) -> dict:
    return {"items": lib.pending_deletions()}


@router.post("/maintenance/cleanup")
def api_retry_cleanup(lib=Depends(deps.open_lib)) -> dict:
    cleaned = 0
    for row in lib.pending_deletions():
        try:
            deps.delete_paper(row["source_id"], cfg=deps.load_config(), lib=lib)
            cleaned += 1
        except CleanupPending:
            pass
    return {"cleaned": cleaned, "remaining": len(lib.pending_deletions()), "items": lib.pending_deletions()}

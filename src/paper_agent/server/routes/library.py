"""论文基础路由：列表、详情（含极速 lite 模式）、更新标签与全链删除。"""

from __future__ import annotations

from fastapi import APIRouter, Depends, Query
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field

from paper_agent import paths
from paper_agent.download import safe_dirname
from paper_agent.server import deps
from paper_agent.services.library_ops import CleanupPending

router = APIRouter()


@router.get("/papers")
def api_papers(
    status: str | None = Query(None, description="按状态过滤"),
    tag: str | None = Query(None, description="按分组标签过滤"),
    q: str | None = Query(None, description="标题/作者/DOI 模糊匹配"),
    limit: int = Query(50, ge=1, le=200),
    offset: int = Query(0, ge=0),
    lib=Depends(deps.open_lib),
) -> dict:
    records = lib.list(status=status, tag=tag)
    if q:
        needle = q.lower()
        records = [
            r for r in records
            if needle in r.paper.title.lower()
            or needle in (r.paper.doi or "").lower()
            or any(needle in a.lower() for a in r.paper.authors)
        ]
    page = [deps.record_to_dict(r) for r in records[offset : offset + limit]]
    return {"total": len(records), "papers": page}


@router.get("/papers/{sid}")
def api_paper_detail(sid: str, lite: bool = Query(False), lib=Depends(deps.open_lib)) -> dict:
    sid = deps.resolve_sid(sid, lib)
    rec = lib.get(sid)
    assert rec is not None

    cfg = deps.load_config()
    out = deps.record_to_dict(rec, with_abstract=True)
    fulltext_path = paths.parsed_dir(cfg) / safe_dirname(rec.paper.source_id) / "full_text.md"

    if lite:
        has_pdf_file = bool(out.get("has_local_file") and out.get("local_file_type") == "pdf")
        out["full_text"] = None if has_pdf_file else (
            fulltext_path.read_text(encoding="utf-8") if fulltext_path.exists() else None
        )
        out["reader_version"] = ""
        out["index_state"] = {"status": "unknown", "chunk_count": None, "can_ask": True}
        return out

    out["full_text"] = fulltext_path.read_text(encoding="utf-8") if fulltext_path.exists() else None

    from paper_agent.rag.splitter import chunk_abstract, split_markdown
    from paper_agent.services.versions import digest, index_current, index_metadata

    out["reader_version"] = digest(out["full_text"] or rec.paper.abstract or "")
    store = deps.VectorStore(paths.vector_dir(cfg))
    if callable(getattr(store, "all_hits", None)):
        hits = store.all_hits(paper_id=sid)
        text = out["full_text"] if out["full_text"] is not None else rec.paper.abstract
        mode = "fulltext" if out["full_text"] is not None else "abstract"
        chunks = (
            split_markdown(text, sid, rec.paper.title)
            if mode == "fulltext"
            else chunk_abstract(sid, rec.paper.title, text)
        )
        current = index_current(store, sid, index_metadata(text, chunks, cfg, mode))
        registered = any(getattr(h, "source_sha256", "") for h in hits)
        state = "ready" if current else "stale" if registered else "legacy" if hits else "unindexed"
        out["index_state"] = {
            "status": state,
            "chunk_count": len(hits),
            "mode": mode,
            "can_ask": state in {"ready", "legacy"},
        }
    else:
        out["index_state"] = {"status": "unknown", "chunk_count": None, "can_ask": False}
    return out


class PaperTagUpdate(BaseModel):
    tag: str | None = Field(None, max_length=60)


@router.patch("/papers/{sid}")
def api_set_paper_tag(sid: str, req: PaperTagUpdate, lib=Depends(deps.open_lib)) -> dict:
    """设置/清除单篇论文分组标签。"""
    sid = deps.resolve_sid(sid, lib)
    lib.set_tag(sid, req.tag)
    rec = lib.get(sid)
    assert rec is not None
    return deps.record_to_dict(rec, with_abstract=True)


class PaperBatchDeleteRequest(BaseModel):
    paper_ids: list[str] = Field(..., min_length=1, max_length=200)


@router.post("/papers/batch-delete")
def api_batch_delete_papers(req: PaperBatchDeleteRequest, lib=Depends(deps.open_lib)) -> dict:
    """批量全链删除：账本 + 向量块 + 原文/解析产物 + 课题关联。"""
    cfg = deps.load_config()
    pending_set = {row["source_id"] for row in lib.pending_deletions()}
    deleted: list[str] = []
    pending_cleanup: list[str] = []
    failed: list[dict[str, str]] = []

    for raw_sid in dict.fromkeys(req.paper_ids):
        try:
            sid = raw_sid if raw_sid in pending_set else deps.resolve_sid(raw_sid, lib)
            ok = deps.delete_paper(sid, cfg=cfg, lib=lib)
            if ok:
                deleted.append(sid)
            else:
                failed.append({"source_id": raw_sid, "detail": "未找到文献"})
        except CleanupPending:
            pending_cleanup.append(raw_sid)
        except Exception as exc:
            failed.append({"source_id": raw_sid, "detail": str(exc)[:160]})

    return {
        "ok": True,
        "deleted": deleted,
        "pending_cleanup": pending_cleanup,
        "failed": failed,
    }


@router.delete("/papers/{sid}")
def api_delete_paper(sid: str, lib=Depends(deps.open_lib)) -> dict:
    """全链删除：账本 + 向量块 + 原文/解析产物。"""
    if sid not in {row["source_id"] for row in lib.pending_deletions()}:
        sid = deps.resolve_sid(sid, lib)
    try:
        ok = deps.delete_paper(sid, cfg=deps.load_config(), lib=lib)
    except CleanupPending as exc:
        return JSONResponse(
            status_code=202,
            content={
                "ok": False,
                "removed": True,
                "cleanup_pending": True,
                "source_id": sid,
                "detail": str(exc),
            },
        )
    return {"ok": ok, "source_id": sid}

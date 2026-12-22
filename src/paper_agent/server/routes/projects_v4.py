"""PaperDesk v4 核心业务路由：工作台汇总、文献库、研究课题、页边高亮批注、阅读进度与研究笔记。"""

from __future__ import annotations

import json
import urllib.parse
from pathlib import Path
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, Query
from fastapi.responses import Response, StreamingResponse
from pydantic import BaseModel, Field

from paper_agent import llm, paths
from paper_agent.models import Paper
from paper_agent.projects import DuplicateProjectError, ProjectStore
from paper_agent.server import deps, jobs
from paper_agent.server.routes.files import _submit_fast_prepare
from paper_agent.services.draft_export import (
    expand_quote_blocks,
    extract_quote_placeholders,
    markdown_to_docx_bytes,
    restore_quote_placeholders,
    safe_filename,
    stream_synthesize_draft,
    strip_outer_markdown_fence,
)
from paper_agent.services.fast_ingest import compute_readiness

router = APIRouter()


def _project_store() -> ProjectStore:
    return ProjectStore(paths.data_dir(deps.load_config()) / "library.db")


def _active_indexing_sids(cfg: dict) -> set[str]:
    busy: set[str] = set()
    for j in jobs.registry_for(cfg).list_jobs():
        if j.status == "running" and j.kind in ("fast_index", "download_papers", "process_paper"):
            for sid in (j.result or {}).get("source_ids") or []:
                busy.add(sid)
            if (j.result or {}).get("source_id"):
                busy.add(j.result["source_id"])
    return busy


def _enrich_paper(
    rec,
    *,
    modes: dict[str, str],
    busy: set[str],
    projects_map: dict[str, list[dict]] | None = None,
) -> dict:
    item = deps.record_to_dict(rec, with_abstract=False)
    sid = rec.paper.source_id
    has_idx = bool(modes.get(sid))
    item["has_index"] = has_idx
    item["index_mode"] = modes.get(sid)
    item["readiness"] = compute_readiness(rec, has_index=has_idx, is_indexing=(sid in busy))
    item["abstract_preview"] = (rec.paper.abstract or "")[:240]
    if projects_map is not None:
        item["projects"] = projects_map.get(sid, [])
    return item


def _vector_modes(cfg: dict) -> dict[str, str]:
    try:
        store = deps.VectorStore(paths.vector_dir(cfg))
        return store.paper_modes() if callable(getattr(store, "paper_modes", None)) else {}
    except Exception:
        return {}


# ---------------------------------------------------------------------------
# 工作台汇总 & 全部文献库
# ---------------------------------------------------------------------------


@router.get("/workbench")
def api_workbench(lib=Depends(deps.open_lib)) -> dict:
    cfg = deps.load_config()
    store = _project_store()
    try:
        projects = store.list_projects()
        recent_reading = store.recent_reading(limit=6)
        all_papers = lib.list()
        total_papers = len(all_papers)
        ready_papers = sum(1 for r in all_papers if r.pdf_path and Path(r.pdf_path).is_file())
        card_count = len(store.list_annotations())
        notebook_count = len(store.list_notebooks())
    finally:
        store.close()

    all_jobs = jobs.registry_for(cfg).list_jobs()
    running_first = [j for j in all_jobs if j.status == "running"]
    recent_other = [
        j for j in all_jobs
        if j.status != "running" and j.kind in ("fast_index", "download_papers")
    ]
    active_jobs = [j.to_dict() for j in (running_first + recent_other)[:6]]

    return {
        "projects": projects,
        "recent_reading": recent_reading,
        "stats": {
            "total_papers": total_papers,
            "ready_papers": ready_papers,
            "project_count": len(projects),
            "card_count": card_count,
            "notebook_count": notebook_count,
        },
        "active_jobs": active_jobs,
    }


def _has_local_file(rec) -> bool:
    return bool(rec.pdf_path and Path(rec.pdf_path).is_file())


@router.get("/library/all")
def api_library_all(
    q: str = "",
    project_id: str | None = None,
    has_pdf: bool | None = None,
    unassigned: bool = False,
    sort: Literal["added_desc", "pdf_first", "year_desc", "citations_desc"] = "added_desc",
    include_index: bool = Query(True),
    limit: int = Query(60, ge=1, le=200),
    offset: int = Query(0, ge=0),
    lib=Depends(deps.open_lib),
) -> dict:
    """全部资料库视图：支持关键词搜索、按课题/未归类/有无全文过滤、排序与分组计数。"""
    cfg = deps.load_config()
    store = _project_store()
    try:
        records = lib.list()
        if project_id:
            allowed = set(store.project_paper_ids(project_id))
            records = [r for r in records if r.paper.source_id in allowed]
        if q.strip():
            needle = q.strip().lower()
            records = [
                r for r in records
                if needle in r.paper.title.lower()
                or needle in (r.paper.doi or "").lower()
                or needle in (r.paper.abstract or "").lower()
                or any(needle in a.lower() for a in r.paper.authors)
            ]

        assigned_ids = set() if project_id else store.assigned_paper_ids()
        unassigned_count = 0 if project_id else sum(1 for r in records if r.paper.source_id not in assigned_ids)
        if unassigned and not project_id:
            records = [r for r in records if r.paper.source_id not in assigned_ids]

        with_pdf_count = sum(1 for r in records if _has_local_file(r))
        abstract_only_count = len(records) - with_pdf_count
        retryable_count = sum(1 for r in records if (not _has_local_file(r)) and bool(r.paper.pdf_urls))
        counts = {
            "all": len(records),
            "with_pdf": with_pdf_count,
            "abstract_only": abstract_only_count,
            "retryable": retryable_count,
            "unassigned": unassigned_count,
        }

        if has_pdf is not None:
            records = [r for r in records if _has_local_file(r) == has_pdf]

        if sort == "pdf_first":
            records = sorted(records, key=lambda r: 0 if _has_local_file(r) else 1)
        elif sort == "year_desc":
            records = sorted(records, key=lambda r: r.paper.year or 0, reverse=True)
        elif sort == "citations_desc":
            records = sorted(
                records,
                key=lambda r: r.paper.citations if r.paper.citations is not None else -1,
                reverse=True,
            )

        total = len(records)
        sliced = records[offset : offset + limit]
        pmap = store.papers_projects_map([r.paper.source_id for r in sliced])
    finally:
        store.close()

    modes = _vector_modes(cfg) if include_index else {}
    busy = _active_indexing_sids(cfg)
    return {
        "total": total,
        "counts": counts,
        "papers": [_enrich_paper(r, modes=modes, busy=busy, projects_map=pmap) for r in sliced],
    }


# ---------------------------------------------------------------------------
# 研究课题（Projects）CRUD + 论文关联 + 外部候选入库建索引
# ---------------------------------------------------------------------------


class ProjectCreate(BaseModel):
    name: str = Field(min_length=1, max_length=80)
    description: str = Field("", max_length=500)
    color: str = Field("#4f46e5", max_length=32)


class ProjectUpdate(BaseModel):
    name: str | None = Field(None, min_length=1, max_length=80)
    description: str | None = Field(None, max_length=500)
    color: str | None = Field(None, max_length=32)


class ProjectPapersAdd(BaseModel):
    paper_ids: list[str] = Field(min_length=1, max_length=200)
    auto_index: bool = False


class ProjectPapersBatchRemove(BaseModel):
    paper_ids: list[str] = Field(min_length=1, max_length=200)


class LibraryBatchFetchRequest(BaseModel):
    paper_ids: list[str] | None = Field(None, max_length=200)
    project_id: str | None = None
    unassigned: bool = False
    max_count: int = Field(50, ge=1, le=200)


class IngestPaperItem(BaseModel):
    source: str
    source_id: str
    title: str
    authors: list[str] = []
    abstract: str = ""
    year: int | None = None
    doi: str | None = None
    citations: int | None = None
    pdf_urls: list[str] = []
    landing_page: str | None = None
    abstract_only: bool = False
    venue: str = ""
    influential_citations: int | None = None
    recent_citations: int | None = None
    upvotes: int | None = None


class LibraryIngestRequest(BaseModel):
    papers: list[IngestPaperItem] = Field(min_length=1, max_length=200)
    project_id: str | None = None
    auto_index: bool = True


@router.get("/projects")
def api_list_projects() -> dict:
    store = _project_store()
    try:
        return {"projects": store.list_projects()}
    finally:
        store.close()


@router.post("/projects", status_code=201)
def api_create_project(req: ProjectCreate) -> dict:
    store = _project_store()
    try:
        return {"project": store.create_project(req.name, req.description, color=req.color)}
    except DuplicateProjectError as exc:
        raise HTTPException(409, str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    finally:
        store.close()


@router.get("/projects/{project_id}")
def api_get_project(project_id: str, lib=Depends(deps.open_lib)) -> dict:
    cfg = deps.load_config()
    store = _project_store()
    try:
        proj = store.get_project(project_id)
        if not proj:
            raise HTTPException(404, "未找到该研究课题")
        pids = store.project_paper_ids(project_id)
        cards = store.list_annotations(project_id=project_id)
        comparisons = store.list_comparisons(project_id)
        drafts = store.list_drafts(project_id)
    finally:
        store.close()

    modes = _vector_modes(cfg)
    busy = _active_indexing_sids(cfg)
    papers = []
    title_map: dict[str, str] = {}
    for pid in pids:
        rec = lib.get(pid)
        if rec is None:
            continue
        title_map[pid] = rec.paper.title
        papers.append(_enrich_paper(rec, modes=modes, busy=busy))

    for c in cards:
        c["paper_title"] = title_map.get(c["paper_id"]) or (
            lib.get(c["paper_id"]).paper.title if lib.get(c["paper_id"]) else c["paper_id"]
        )

    return {
        "project": proj,
        "papers": papers,
        "cards": cards,
        "comparisons": comparisons,
        "drafts": drafts,
    }


@router.patch("/projects/{project_id}")
def api_update_project(project_id: str, req: ProjectUpdate) -> dict:
    store = _project_store()
    try:
        return {
            "project": store.update_project(
                project_id, name=req.name, description=req.description, color=req.color
            )
        }
    except KeyError as exc:
        raise HTTPException(404, str(exc)) from exc
    except DuplicateProjectError as exc:
        raise HTTPException(409, str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    finally:
        store.close()


@router.delete("/projects/{project_id}")
def api_delete_project(project_id: str) -> dict:
    store = _project_store()
    try:
        if not store.delete_project(project_id):
            raise HTTPException(404, "未找到该研究课题")
        return {"ok": True}
    finally:
        store.close()


@router.post("/projects/{project_id}/papers")
def api_add_papers_to_project(project_id: str, req: ProjectPapersAdd, lib=Depends(deps.open_lib)) -> dict:
    cfg = deps.load_config()
    valid_ids = [pid for pid in req.paper_ids if lib.get(pid) is not None]
    if not valid_ids:
        raise HTTPException(400, "未找到可添加的有效论文")
    store = _project_store()
    try:
        added = store.add_papers(project_id, valid_ids)
    except KeyError as exc:
        raise HTTPException(404, str(exc)) from exc
    finally:
        store.close()

    job = _submit_fast_prepare(valid_ids, cfg, project_id=project_id).to_dict() if req.auto_index else None
    return {"ok": True, "added": added, "paper_ids": valid_ids, "index_job": job}


@router.delete("/projects/{project_id}/papers/{paper_id:path}")
def api_remove_paper_from_project(project_id: str, paper_id: str) -> dict:
    store = _project_store()
    try:
        store.remove_paper(project_id, paper_id)
        return {"ok": True}
    finally:
        store.close()


@router.post("/projects/{project_id}/papers/batch-remove")
def api_batch_remove_papers_from_project(project_id: str, req: ProjectPapersBatchRemove) -> dict:
    store = _project_store()
    try:
        if not store.get_project(project_id):
            raise HTTPException(404, "未找到该研究课题")
        removed = store.remove_papers(project_id, req.paper_ids)
        return {"ok": True, "removed": removed}
    finally:
        store.close()


@router.post("/library/batch-fetch", status_code=202)
def api_library_batch_fetch(req: LibraryBatchFetchRequest, lib=Depends(deps.open_lib)) -> dict:
    """批量后台尝试获取尚无本地 PDF 但已有下载链接的文献全文，并自动建索引。"""
    cfg = deps.load_config()
    if req.paper_ids is not None:
        candidates = [lib.get(pid) for pid in dict.fromkeys(req.paper_ids)]
        records = [r for r in candidates if r is not None]
    else:
        records = lib.list()
        if req.project_id:
            store = _project_store()
            try:
                allowed = set(store.project_paper_ids(req.project_id))
            finally:
                store.close()
            records = [r for r in records if r.paper.source_id in allowed]
        elif req.unassigned:
            store = _project_store()
            try:
                assigned_ids = store.assigned_paper_ids()
            finally:
                store.close()
            records = [r for r in records if r.paper.source_id not in assigned_ids]

    eligible = [
        r.paper.source_id
        for r in records
        if (not _has_local_file(r)) and bool(r.paper.pdf_urls)
    ]
    if req.paper_ids is None:
        eligible = eligible[: req.max_count]
    skipped = max(0, len(records) - len(eligible))
    if not eligible:
        return {"ok": True, "submitted": 0, "skipped": skipped, "job": None}

    job = _submit_fast_prepare(eligible, cfg, project_id=req.project_id)
    return {
        "ok": True,
        "submitted": len(eligible),
        "skipped": skipped,
        "job": job.to_dict(),
    }


_TRANSIENT_FETCH_CODES = {"network", "rate_limited", "source_error", "metadata_unavailable"}


def _candidate_bucket(rec) -> str:
    if not rec.download_attempts:
        return "fresh"
    if (rec.error_code or "") in _TRANSIENT_FETCH_CODES:
        return "transient"
    return "restricted"


@router.get("/library/fetch-candidates")
def api_library_fetch_candidates(
    q: str = "",
    project_id: str | None = None,
    unassigned: bool = False,
    lib=Depends(deps.open_lib),
) -> dict:
    """列出当前范围内无本地 PDF 但具备下载链接的候选文献，供用户自主勾选下载。"""
    store = _project_store()
    try:
        records = lib.list()
        if project_id:
            allowed = set(store.project_paper_ids(project_id))
            records = [r for r in records if r.paper.source_id in allowed]
        elif unassigned:
            assigned_ids = store.assigned_paper_ids()
            records = [r for r in records if r.paper.source_id not in assigned_ids]

        if q.strip():
            needle = q.strip().lower()
            records = [
                r for r in records
                if needle in r.paper.title.lower()
                or needle in (r.paper.doi or "").lower()
                or any(needle in a.lower() for a in r.paper.authors)
                or any(needle in u.lower() for u in (r.paper.pdf_urls or []))
            ]

        eligible = [r for r in records if (not _has_local_file(r)) and bool(r.paper.pdf_urls)]
        bucket_rank = {"fresh": 0, "transient": 1, "restricted": 2}
        eligible.sort(
            key=lambda r: (
                bucket_rank[_candidate_bucket(r)],
                -(r.paper.citations if r.paper.citations is not None else -1),
                -(r.paper.year or 0),
            )
        )
        pmap = store.papers_projects_map([r.paper.source_id for r in eligible])
    finally:
        store.close()

    counts = {"total": len(eligible), "fresh": 0, "transient": 0, "restricted": 0}
    candidates: list[dict] = []
    for rec in eligible:
        bucket = _candidate_bucket(rec)
        counts[bucket] += 1
        item = deps.record_to_dict(rec, with_abstract=False)
        item["projects"] = pmap.get(rec.paper.source_id, [])
        item["bucket"] = bucket
        candidates.append(item)

    return {"total": len(candidates), "counts": counts, "papers": candidates}


def _enrich_job(job: jobs.Job, lib) -> dict:
    data = job.to_dict()
    result = data.get("result") or {}
    items = result.get("items") or []
    enriched_items: list[dict] = []
    succeeded = 0
    failed = 0
    cancelled = 0
    for raw in items:
        item = dict(raw)
        sid = item.get("source_id") or ""
        rec = lib.get(sid) if sid else None
        if rec is not None:
            item["in_library"] = True
            item.setdefault("title", rec.paper.title)
            if not item.get("title") or item["title"] == sid:
                item["title"] = rec.paper.title
            item["has_local_file"] = _has_local_file(rec)
            item["doi"] = rec.paper.doi
            item["landing_page"] = rec.paper.landing_page
            item["pdf_urls"] = rec.paper.pdf_urls
            item["year"] = rec.paper.year
            item["error_code"] = rec.error_code
        else:
            item["in_library"] = False
            item.setdefault("title", sid)
            item.setdefault("has_local_file", False)
        st = item.get("status")
        # 兼容历史任务：老任务下载失败落入 abstract_only 时曾被标为 done
        if st == "done" and item.get("state") in ("abstract_only", "needs_pdf") and not item.get("has_local_file"):
            st = "failed"
            item["status"] = "failed"
            if item.get("detail") == "已就绪":
                item["detail"] = "未能自动获取 PDF，可通过原文链接手动下载后补传"
        if st == "done":
            succeeded += 1
        elif st == "failed":
            failed += 1
        elif st in ("cancelled", "interrupted"):
            cancelled += 1
        enriched_items.append(item)

    result["items"] = enriched_items
    result["total"] = result.get("total") or len(enriched_items)
    result["succeeded"] = succeeded
    result["failed"] = failed
    result["cancelled"] = cancelled
    data["result"] = result
    return data


@router.get("/jobs")
def api_list_jobs(limit: int = Query(12, ge=1, le=50), lib=Depends(deps.open_lib)) -> dict:
    """列出最近的 PDF 获取与建索引后台任务（按最新优先，附带逐篇标题与原文链接）。"""
    cfg = deps.load_config()
    all_jobs = [
        j for j in jobs.registry_for(cfg).list_jobs()
        if j.kind in ("fast_index", "download_papers")
    ]
    running = [j for j in all_jobs if j.status == "running"]
    others = [j for j in all_jobs if j.status != "running"]
    selected = (running + others)[:limit]
    return {"jobs": [_enrich_job(j, lib) for j in selected]}


@router.get("/jobs/{job_id}")
def api_get_job(job_id: str, lib=Depends(deps.open_lib)) -> dict:
    cfg = deps.load_config()
    job = jobs.registry_for(cfg).get(job_id)
    if job is None:
        raise HTTPException(404, "未找到该任务")
    return {"job": _enrich_job(job, lib)}


@router.post("/jobs/{job_id}/cancel")
def api_cancel_job(job_id: str, lib=Depends(deps.open_lib)) -> dict:
    """请求停止正在执行的批量 PDF 获取任务（当前篇完成后立即停止剩余队列）。"""
    cfg = deps.load_config()
    reg = jobs.registry_for(cfg)
    job = reg.get(job_id)
    if job is None:
        raise HTTPException(404, "未找到该任务")
    if job.status != "running":
        raise HTTPException(409, "该任务已结束，无需停止")
    updated = reg.request_cancel(job_id)
    assert updated is not None
    return {"ok": True, "job": _enrich_job(updated, lib)}


@router.delete("/jobs/{job_id}")
def api_delete_job(job_id: str) -> dict:
    """清理已完成或已停止的任务记录（运行中的任务需先停止）。"""
    cfg = deps.load_config()
    reg = jobs.registry_for(cfg)
    job = reg.get(job_id)
    if job is None:
        raise HTTPException(404, "未找到该任务")
    if job.status == "running":
        raise HTTPException(409, "任务仍在运行，请先停止后再清理")
    reg.delete(job_id)
    return {"ok": True}


@router.post("/library/ingest")
def api_library_ingest(req: LibraryIngestRequest, lib=Depends(deps.open_lib)) -> dict:
    """在线找论文直接加入文献库（可选同时归入某个课题分组），并在后台自动下载 PDF 与建索引。"""
    cfg = deps.load_config()
    store = _project_store()
    proj = None
    try:
        if req.project_id:
            proj = store.get_project(req.project_id)
            if not proj:
                raise HTTPException(404, "未找到目标课题")
        papers = [
            Paper(
                source=p.source,
                source_id=p.source_id,
                title=p.title,
                authors=p.authors,
                abstract=p.abstract,
                year=p.year,
                doi=p.doi,
                citations=p.citations,
                pdf_urls=p.pdf_urls,
                landing_page=p.landing_page,
                abstract_only=p.abstract_only,
            )
            for p in req.papers
        ]
        ing = deps.ingest_papers(papers, lib=lib, tag=proj["name"] if proj else "")
        if proj and ing.selected_ids:
            store.add_papers(proj["id"], ing.selected_ids)
    finally:
        store.close()

    job = (
        _submit_fast_prepare(ing.selected_ids, cfg, project_id=proj["id"] if proj else None).to_dict()
        if (req.auto_index and ing.selected_ids)
        else None
    )
    return {
        "ok": True,
        "ingested": len(ing.new_papers),
        "duplicates": ing.duplicates,
        "selected_ids": ing.selected_ids,
        "index_job": job,
    }


# ---------------------------------------------------------------------------
# 页边批注卡片（三色高亮：yellow / blue / red）
# ---------------------------------------------------------------------------


class AnnotationCreate(BaseModel):
    paper_id: str
    project_id: str | None = None
    color: Literal["yellow", "blue", "red"] = "yellow"
    quote: str = Field("", max_length=6000)
    note: str = Field("", max_length=12000)
    page: int = Field(1, ge=1)
    section: str = Field("", max_length=160)
    bbox: list[dict[str, float]] = []


class AnnotationUpdate(BaseModel):
    color: Literal["yellow", "blue", "red"] | None = None
    note: str | None = Field(None, max_length=12000)
    quote: str | None = Field(None, max_length=6000)


@router.get("/annotations")
def api_list_annotations(
    paper_id: str | None = None,
    project_id: str | None = None,
    color: str | None = None,
    q: str = "",
    lib=Depends(deps.open_lib),
) -> dict:
    store = _project_store()
    try:
        cards = store.list_annotations(paper_id=paper_id, project_id=project_id, color=color, q=q)
    finally:
        store.close()
    for c in cards:
        rec = lib.get(c["paper_id"])
        c["paper_title"] = rec.paper.title if rec else c["paper_id"]
    return {"cards": cards}


@router.post("/annotations", status_code=201)
def api_create_annotation(req: AnnotationCreate, lib=Depends(deps.open_lib)) -> dict:
    if not lib.get(req.paper_id):
        raise HTTPException(404, f"论文不存在：{req.paper_id}")
    if not req.quote.strip() and not req.note.strip():
        raise HTTPException(400, "摘录原文或批注内容不能同时为空")
    store = _project_store()
    try:
        card = store.create_annotation(
            paper_id=req.paper_id,
            project_id=req.project_id,
            color=req.color,
            quote=req.quote,
            note=req.note,
            page=req.page,
            section=req.section,
            bbox=req.bbox,
        )
        rec = lib.get(req.paper_id)
        card["paper_title"] = rec.paper.title if rec else req.paper_id
        return {"card": card}
    finally:
        store.close()


@router.patch("/annotations/{card_id}")
def api_update_annotation(card_id: str, req: AnnotationUpdate) -> dict:
    store = _project_store()
    try:
        card = store.update_annotation(card_id, color=req.color, note=req.note, quote=req.quote)
        return {"card": card}
    except KeyError as exc:
        raise HTTPException(404, str(exc)) from exc
    finally:
        store.close()


@router.delete("/annotations/{card_id}")
def api_delete_annotation(card_id: str) -> dict:
    store = _project_store()
    try:
        if not store.delete_annotation(card_id):
            raise HTTPException(404, "卡片不存在")
        return {"ok": True}
    finally:
        store.close()


# ---------------------------------------------------------------------------
# 阅读进度记录
# ---------------------------------------------------------------------------


class ReadingProgressIn(BaseModel):
    last_page: int = Field(1, ge=1)
    total_pages: int = Field(1, ge=1)
    project_id: str | None = None


@router.put("/papers/{sid}/progress")
def api_save_reading_progress(sid: str, req: ReadingProgressIn, lib=Depends(deps.open_lib)) -> dict:
    sid = deps.resolve_sid(sid, lib)
    store = _project_store()
    try:
        return store.record_reading_progress(
            sid, last_page=req.last_page, total_pages=req.total_pages, project_id=req.project_id
        )
    finally:
        store.close()


# ---------------------------------------------------------------------------
# 通用研究笔记文档（不强依赖课题，支持读写、AI 串联润色与导出）
# ---------------------------------------------------------------------------


class NotebookSaveIn(BaseModel):
    id: str | None = None
    title: str = Field(..., min_length=1, max_length=120)
    content: str = Field("", max_length=200000)
    project_id: str | None = None
    paper_id: str | None = None


class NotebookPolishIn(BaseModel):
    title: str = Field("", max_length=120)
    content: str = Field("", max_length=60000)
    instruction: str = Field("", max_length=2000)
    mode: Literal["replace", "append"] = "replace"
    project_id: str | None = None
    model: str | None = Field(None, max_length=160)


class NotebookExportIn(BaseModel):
    title: str = Field("研究笔记", max_length=120)
    content: str = Field("", max_length=200000)
    format: Literal["md", "docx"] = "md"


def _build_export_response(title: str, content: str, fmt: Literal["md", "docx"]) -> Response:
    stem = safe_filename(title, fallback="research-note")
    if fmt == "docx":
        data = markdown_to_docx_bytes(title, content)
        filename = f"{stem}.docx"
        encoded = urllib.parse.quote(filename)
        return Response(
            content=data,
            media_type="application/vnd.openxmlformats-officedocument.wordprocessingml.document",
            headers={"Content-Disposition": f"attachment; filename=\"note.docx\"; filename*=UTF-8''{encoded}"},
        )
    expanded = expand_quote_blocks(content)
    filename = f"{stem}.md"
    encoded = urllib.parse.quote(filename)
    return Response(
        content=expanded.encode("utf-8"),
        media_type="text/markdown; charset=utf-8",
        headers={"Content-Disposition": f"attachment; filename=\"note.md\"; filename*=UTF-8''{encoded}"},
    )


@router.get("/notebooks")
def api_list_notebooks(
    project_id: str | None = None,
    paper_id: str | None = None,
    q: str = "",
) -> dict:
    store = _project_store()
    try:
        return {"notebooks": store.list_notebooks(project_id=project_id, paper_id=paper_id, q=q)}
    finally:
        store.close()


@router.put("/notebooks")
def api_save_notebook(req: NotebookSaveIn) -> dict:
    store = _project_store()
    try:
        nb = store.upsert_draft(
            project_id=req.project_id or "",
            paper_id=req.paper_id or "",
            title=req.title,
            content=req.content,
            draft_id=req.id,
        )
        return {"notebook": nb}
    finally:
        store.close()


@router.delete("/notebooks/{notebook_id}")
def api_delete_notebook(notebook_id: str) -> dict:
    store = _project_store()
    try:
        if not store.delete_draft(notebook_id):
            raise HTTPException(404, "笔记文档不存在")
        return {"ok": True}
    finally:
        store.close()


@router.post("/notebooks/polish")
def api_polish_notebook(req: NotebookPolishIn, lib=Depends(deps.open_lib)):
    """流式调用模型进行研究笔记起草、续写或串联润色，保留原文引用页码与 :::quote 摘录卡。"""
    if not req.content.strip() and not req.instruction.strip() and not req.title.strip():
        raise HTTPException(400, "请先输入笔记内容、标题或写作要求")
    cfg = deps.load_config()
    proj = None
    context_lines: list[str] = []
    if req.project_id:
        store = _project_store()
        try:
            proj = store.get_project(req.project_id)
            if proj:
                pids = store.project_paper_ids(req.project_id)
                for pid in pids[:10]:
                    rec = lib.get(pid)
                    if rec:
                        ab = (rec.paper.abstract or "")[:240]
                        context_lines.append(f"- 《{rec.paper.title}》({rec.paper.year or '?'})：{ab}")
                cards = store.list_annotations(project_id=req.project_id)[:8]
                for c in cards:
                    rec = lib.get(c["paper_id"])
                    pt = rec.paper.title if rec else c["paper_id"]
                    context_lines.append(
                        f"- 摘录（《{pt}》, p.{c.get('page', 1)}）：{c.get('quote', '')[:160]}"
                        + (f"｜批注：{c.get('note', '')[:120]}" if c.get("note") else "")
                    )
        finally:
            store.close()

    _, quote_map, _ = extract_quote_placeholders(req.content) if (req.mode == "replace" and req.content.strip()) else ("", {}, [])
    context_summary = "\n".join(context_lines)

    def _gen():
        chunks: list[str] = []
        try:
            for ev in stream_synthesize_draft(
                proj,
                req.content,
                title=req.title,
                instruction=req.instruction,
                mode=req.mode,
                context_summary=context_summary,
                cfg=cfg,
                model_override=req.model,
            ):
                if ev["type"] == "content":
                    delta = ev["delta"]
                    chunks.append(delta)
                    yield f"data: {json.dumps({'type': 'token', 'delta': delta}, ensure_ascii=False)}\n\n"
                elif ev["type"] == "complete":
                    raw_out = "".join(chunks)
                    final_md = (
                        restore_quote_placeholders(raw_out, quote_map)
                        if quote_map
                        else strip_outer_markdown_fence(raw_out)
                    )
                    yield f"data: {json.dumps({'type': 'done', 'final_content': final_md, 'usage': ev['response'].usage}, ensure_ascii=False)}\n\n"
        except llm.ModelAccessError as exc:
            models = (cfg.get("llm") or {}).get("models") or []
            fallbacks = [m for m in models if isinstance(m, dict) and m.get("id") != exc.model]
            yield f"data: {json.dumps({'type': 'model_error', 'code': exc.code, 'model': exc.model, 'message': exc.user_message, 'fallback_models': fallbacks}, ensure_ascii=False)}\n\n"

    return StreamingResponse(
        _gen(),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )


@router.post("/notebooks/export")
def api_export_notebook(req: NotebookExportIn):
    return _build_export_response(req.title, req.content, req.format)

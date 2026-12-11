"""论文发现：检索预览、入库、全文下载任务与下载重试。"""

from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field

from paper_agent import paths
from paper_agent.models import Paper
from paper_agent.server import deps, jobs
from paper_agent.services.search import PreviewResult

router = APIRouter()


class SearchRequest(BaseModel):
    query: str = Field(min_length=1, max_length=500)
    sources: str = "openalex,europepmc,arxiv"
    max_results: int = Field(10, ge=1, le=50)
    year_from: int | None = Field(None, ge=1900, le=2100)
    raw: bool = False
    # 高级检索条件（M13）
    field: str = Field("all", pattern="^(all|title|abstract)$")
    author: str = Field("", max_length=120)
    sort: str = Field("relevance", pattern="^(relevance|citations|newest)$")
    min_citations: int | None = Field(None, ge=0)
    oa_only: bool = False
    year_to: int | None = Field(None, ge=1900, le=2100)


@router.post("/search")
def api_search(req: SearchRequest, lib=Depends(deps.open_lib)) -> dict:
    """检索预览：不写库，返回候选清单（已在库中的带 duplicate_of 标记）。"""
    cfg = deps.load_config()
    try:
        preview = deps.search_sources(
            req.query, lib=lib, cfg=cfg, sources=req.sources,
            max_results=req.max_results, year_from=req.year_from, raw=req.raw,
            field=req.field, author=req.author or None, sort=req.sort,
            min_citations=req.min_citations, oa_only=req.oa_only, year_to=req.year_to,
        )
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    except RuntimeError as exc:  # 缺 Key 等环境问题
        raise HTTPException(503, str(exc)) from exc
    return _preview_to_dict(preview)


def _preview_to_dict(preview: PreviewResult) -> dict:
    return {
        "candidates": [
            {
                **deps.paper_to_dict(c.paper),
                "abstract": c.paper.abstract,
                "duplicate_of": c.duplicate_of,
            }
            for c in preview.candidates
        ],
        "total_hits": preview.total_hits,
        "notes": preview.notes,
        "source_hits": preview.source_hits,
        "topics": preview.plan.get("topics", []),
        "optimized": preview.plan.get("optimized", False),
    }


class PaperIn(BaseModel):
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


class IngestRequest(BaseModel):
    papers: list[PaperIn] = Field(min_length=1, max_length=200)
    tag: str = Field("", max_length=60)
    download_fulltext: bool = False


@router.post("/papers/ingest")
def api_ingest(req: IngestRequest, lib=Depends(deps.open_lib)) -> dict:
    """入库预览时选中的候选；重复项幂等合并（不重复计数为新论文）。

    勾选「保存并下载全文」时，只保留真的拿到全文的新记录：
    下载失败或没有开放全文的，下载任务结束时会整条撤销，避免库里堆一堆
    点不开原文的空壳。库内原有的记录（duplicate 合并来的）不受影响。
    """
    papers = [
        Paper(
            source=p.source, source_id=p.source_id, title=p.title, authors=p.authors,
            abstract=p.abstract, year=p.year, doi=p.doi, citations=p.citations,
            pdf_urls=p.pdf_urls, landing_page=p.landing_page, abstract_only=p.abstract_only,
        )
        for p in req.papers
    ]
    result = deps.ingest_papers(papers, lib=lib, tag=req.tag or None)
    download_job = None
    if req.download_fulltext:
        # 只有本次新建的记录才允许在下载失败时撤销
        new_ids = {r.paper.source_id for r in result.new_papers}
        download_job = _submit_download(result.selected_ids, deps.load_config(), purge_ids=new_ids).to_dict()
    return {
        "ingested": len(result.new_papers),
        "duplicates": result.duplicates,
        "papers": [deps.record_to_dict(r) for r in result.new_papers],
        "download_job": download_job,
        "selected_ids": result.selected_ids,
    }


def _submit_download(ids: list[str], cfg: dict, *, retry_of: str | None = None,
                     purge_ids: set[str] | None = None,
                     bypass_cooldown: bool = False) -> jobs.Job:
    ids = list(dict.fromkeys(ids))
    purge = set(purge_ids or ())

    def run(progress: dict) -> dict:
        worker_lib = paths.library(cfg)
        try:
            return deps.download_selected_papers(ids, cfg, worker_lib, progress, purge_ids=purge,
                                                 bypass_cooldown=bypass_cooldown)
        finally:
            worker_lib.close()

    return jobs.registry_for(cfg).submit("download_papers", run, result={
        "source_ids": ids, "retry_of": retry_of, "total": len(ids), "completed": 0,
        "items": [{"source_id": sid, "title": "", "status": "pending", "detail": "等待下载"} for sid in ids],
    })


class DownloadRequest(BaseModel):
    source_ids: list[str] = Field(min_length=1, max_length=200)


@router.post("/papers/download", status_code=202)
def api_download_papers(req: DownloadRequest, lib=Depends(deps.open_lib)) -> dict:
    ids = [deps.resolve_sid(sid, lib) for sid in req.source_ids]
    return _submit_download(ids, deps.load_config()).to_dict()


@router.post("/jobs/{job_id}/retry", status_code=202)
def api_retry_download(job_id: str) -> dict:
    cfg = deps.load_config()
    previous = jobs.registry_for(cfg).get(job_id)
    if previous is None:
        raise HTTPException(404, "任务不存在")
    if previous.kind != "download_papers" or previous.status == "running":
        raise HTTPException(409, "仅可重试已结束或中断的下载任务")
    items = previous.to_dict()["result"].get("items", [])
    ids = [row["source_id"] for row in items
           if row.get("status") in {"failed", "no_link", "cooldown", "pending", "running", "interrupted"}]
    if not ids:
        raise HTTPException(409, "没有可重试的未完成项")
    # 显式重试表达用户意图：绕过冷却立即再试一轮
    return _submit_download(ids, cfg, retry_of=job_id, bypass_cooldown=True).to_dict()

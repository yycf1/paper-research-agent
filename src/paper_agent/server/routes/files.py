"""文件服务：原文查看/上传、解析产物插图。"""

from __future__ import annotations

import shutil
import time
import uuid
from pathlib import Path
from typing import Annotated

from fastapi import APIRouter, Depends, File, Form, HTTPException, Query, UploadFile
from fastapi.responses import FileResponse
from pydantic import BaseModel, Field

from paper_agent import paths
from paper_agent.download import safe_dirname
from paper_agent.parsing import locate_quote_in_pdf
from paper_agent.server import deps, jobs
from paper_agent.services.fast_ingest import ensure_layout_json, fast_prepare_paper, fast_toc_layout
from paper_agent.services.library_ops import UnsupportedFormat
from paper_agent.services.versions import file_digest

router = APIRouter()

MAX_UPLOAD_BYTES = 50 * 1024 * 1024  # 50MB


def _original_path(sid: str, lib) -> Path:
    sid = deps.resolve_sid(sid, lib)
    rec = lib.get(sid)
    path = Path(rec.pdf_path).resolve() if rec.pdf_path else None
    root = (paths.papers_dir(deps.load_config()) / safe_dirname(sid)).resolve()
    if path is None or not path.is_file():
        raise HTTPException(404, "尚未保存本地全文，请先下载或给此记录上传全文")
    base = paths.papers_dir(deps.load_config()).resolve()
    if root == base or not root.is_relative_to(base) or not path.is_relative_to(root) or path.suffix.lower() not in {".pdf", ".docx"}:
        raise HTTPException(403, "全文路径不在该论文的受管目录中")
    return path


FileVersion = Annotated[str | None, Query(pattern=r"^[a-f0-9]{64}$")]


@router.get("/papers/{sid}/file")
def api_original_file(sid: str, version: FileVersion = None, lib=Depends(deps.open_lib)):
    path = _original_path(sid, lib)
    if version is not None and file_digest(path) != version:
        raise HTTPException(409, "原文件版本已变化，引用页码已失效")
    pdf = path.suffix.lower() == ".pdf"
    return FileResponse(
        path,
        media_type="application/pdf" if pdf else "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
        filename=path.name,
        content_disposition_type="inline" if pdf else "attachment",
        headers={"Cache-Control": "private, max-age=3600"},
    )


@router.post("/papers/{sid}/fulltext")
def api_attach_fulltext(sid: str, file: UploadFile = File(...), replace_existing: bool = Form(False),
                        lib=Depends(deps.open_lib)) -> dict:
    sid = deps.resolve_sid(sid, lib)
    return _receive_upload(file, lib, target_sid=sid, replace_existing=replace_existing)


@router.get("/papers/{sid}/asset/{name:path}")
def api_paper_asset(sid: str, name: str, lib=Depends(deps.open_lib)):
    """解析产物里的插图/公式图片。正文 Markdown 以 `images/xxx.png` 相对路径引用。"""
    sid = deps.resolve_sid(sid, lib)
    root = (paths.parsed_dir(deps.load_config()) / safe_dirname(sid)).resolve()
    target = (root / name).resolve()
    if not target.is_file() or not target.is_relative_to(root) or target.suffix.lower() != ".png":
        raise HTTPException(404, "图片不存在，可能需要在详情页重新处理本文")
    return FileResponse(target, media_type="image/png", headers={"Cache-Control": "public, max-age=86400"})


class LocateQuoteRequest(BaseModel):
    quote: str = Field(min_length=2, max_length=2000)
    page: int | None = Field(None, ge=1)


@router.get("/papers/{sid}/layout")
def api_paper_layout(sid: str, fast: bool = Query(False), lib=Depends(deps.open_lib)) -> dict:
    """获取论文版面坐标索引（章节目录 toc、表格列表与块级归一化 bbox）；fast=true 时毫秒级仅返书签目录不阻塞首屏。"""
    sid = deps.resolve_sid(sid, lib)
    cfg = deps.load_config()
    layout = fast_toc_layout(sid, cfg, lib) if fast else ensure_layout_json(sid, cfg, lib)
    if layout is None:
        return {"total_pages": 1, "pages": [], "toc": [], "tables": [], "blocks": []}
    return layout


@router.post("/papers/{sid}/locate")
def api_locate_quote(sid: str, req: LocateQuoteRequest, lib=Depends(deps.open_lib)) -> dict:
    """将引文或摘录精确定位到原版 PDF 的页码与归一化矩形框列表（bbox）。"""
    sid = deps.resolve_sid(sid, lib)
    rec = lib.get(sid)
    if rec and rec.pdf_path and Path(rec.pdf_path).is_file() and Path(rec.pdf_path).suffix.lower() == ".pdf":
        hit = locate_quote_in_pdf(Path(rec.pdf_path), req.quote, page=req.page)
        if hit:
            return {"found": True, **hit}
    return {"found": False, "page": req.page or 1, "rects": []}


@router.post("/papers/{sid}/fast-index", status_code=202)
def api_fast_index_paper(sid: str, lib=Depends(deps.open_lib)) -> dict:
    """3 秒级快速解析与自动索引任务（下载→版面/表格/bbox→向量索引）。"""
    sid = deps.resolve_sid(sid, lib)
    cfg = deps.load_config()
    return _submit_fast_prepare([sid], cfg).to_dict()


def _submit_fast_prepare(sids: list[str], cfg: dict, *, project_id: str | None = None) -> jobs.Job:
    unique = list(dict.fromkeys(sids))
    titles: dict[str, str] = {}
    pre_lib = paths.library(cfg)
    try:
        for pid in unique:
            rec = pre_lib.get(pid)
            titles[pid] = rec.paper.title if rec is not None else pid
    finally:
        pre_lib.close()

    def _run(result: dict) -> dict:
        wlib = paths.library(cfg)
        try:
            items = result.get("items") or []
            succeeded = 0
            failed = 0
            cancelled_count = 0
            completed = 0
            for idx, paper_id in enumerate(unique):
                if result.get("cancel_requested"):
                    for rest in items[idx:]:
                        if rest.get("status") == "pending":
                            rest["status"] = "cancelled"
                            rest["detail"] = "已停止"
                            cancelled_count += 1
                    result["cancelled"] = cancelled_count
                    result["current_source_id"] = None
                    result["updated_at"] = time.time()
                    break

                item = items[idx] if idx < len(items) else {"source_id": paper_id, "title": titles.get(paper_id, paper_id)}
                item["status"] = "running"
                item["detail"] = "正在准备…"
                result["current_source_id"] = paper_id
                result["updated_at"] = time.time()

                def _on_progress(_step: str, msg: str, it=item) -> None:
                    it["detail"] = msg
                    result["updated_at"] = time.time()

                try:
                    out = fast_prepare_paper(
                        paper_id,
                        cfg,
                        wlib,
                        progress=_on_progress,
                    )
                    state = out.get("state") or "abstract_only"
                    item["state"] = state
                    item["elapsed_ms"] = out.get("elapsed_ms")
                    if state == "ready":
                        item["status"] = "done"
                        item["pdf_downloaded"] = True
                        item["detail"] = out.get("index_note") or "已获取 PDF 并就绪"
                        succeeded += 1
                    else:
                        item["status"] = "failed"
                        item["pdf_downloaded"] = False
                        item["detail"] = out.get("download_note") or "未能自动获取 PDF，请通过原文链接手动下载后补传"
                        failed += 1
                except Exception as exc:
                    item["status"] = "failed"
                    item["pdf_downloaded"] = False
                    item["detail"] = str(exc)[:200]
                    failed += 1
                completed += 1
                result["completed"] = completed
                result["succeeded"] = succeeded
                result["failed"] = failed
                result["updated_at"] = time.time()

            result["current_source_id"] = None
            result["succeeded"] = succeeded
            result["failed"] = failed
            result["cancelled"] = cancelled_count
            result["updated_at"] = time.time()
            return result
        finally:
            wlib.close()

    return jobs.registry_for(cfg).submit(
        "fast_index",
        _run,
        result={
            "project_id": project_id,
            "source_ids": unique,
            "total": len(unique),
            "completed": 0,
            "succeeded": 0,
            "failed": 0,
            "cancelled": 0,
            "cancel_requested": False,
            "current_source_id": None,
            "updated_at": time.time(),
            "items": [
                {"source_id": pid, "title": titles.get(pid, pid), "status": "pending", "detail": "等待处理"}
                for pid in unique
            ],
        },
    )


@router.post("/papers/upload", status_code=201)
def api_upload_paper(
    file: UploadFile = File(...),
    project_id: str | None = Form(None),
    auto_index: bool = Form(True),
    lib=Depends(deps.open_lib),
) -> dict:
    """上传本地 PDF/DOCX：内容哈希幂等，可选直接加入指定课题并后台 3 秒级自动建索引。"""
    res = _receive_upload(file, lib)
    sid = res["paper"]["source_id"]
    cfg = deps.load_config()
    if project_id:
        from paper_agent.projects import ProjectStore

        pstore = ProjectStore(paths.data_dir(cfg) / "library.db")
        try:
            if pstore.get_project(project_id):
                pstore.add_papers(project_id, [sid])
        finally:
            pstore.close()
    if auto_index and res["paper"].get("has_local_file"):
        res["index_job"] = _submit_fast_prepare([sid], cfg, project_id=project_id).to_dict()
    return res


def _receive_upload(file: UploadFile, lib, *, target_sid: str | None = None, replace_existing: bool = False) -> dict:
    cfg = deps.load_config()
    name = file.filename or "document.pdf"
    upload_dir = paths.data_dir(cfg) / "uploads" / uuid.uuid4().hex[:8]
    upload_dir.mkdir(parents=True, exist_ok=True)
    dest = upload_dir / Path(name).name
    try:
        size = 0
        with dest.open("wb") as out:
            while chunk := file.file.read(1024 * 1024):
                size += len(chunk)
                if size > MAX_UPLOAD_BYTES:
                    raise HTTPException(413, "文件超过 50MB 上限")
                out.write(chunk)
        try:
            warning = None
            if target_sid:
                existing = lib.get(target_sid)
                # 弱校验在上传落盘前做：题录与文件不一致时给警告（不拦截，用户可确认）
                if existing is not None:
                    warning = deps.fulltext_mismatch_warning(dest, existing)
                rec, is_new = deps.attach_fulltext(dest, target_sid, cfg=cfg, lib=lib, replace_existing=replace_existing), False
            else:
                rec, is_new = deps.import_local_file(dest, cfg=cfg, lib=lib)
        except FileExistsError as exc:
            raise HTTPException(409, str(exc)) from exc
        except UnsupportedFormat as exc:
            raise HTTPException(400, str(exc)) from exc
        return {"is_new": is_new, "paper": deps.record_to_dict(rec, with_abstract=True),
                "mismatch_warning": warning}
    finally:
        shutil.rmtree(upload_dir, ignore_errors=True)

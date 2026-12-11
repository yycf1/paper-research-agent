"""文件服务：原文查看/上传、解析产物插图。"""

from __future__ import annotations

import shutil
import uuid
from pathlib import Path
from typing import Annotated

from fastapi import APIRouter, Depends, File, Form, HTTPException, Query, UploadFile
from fastapi.responses import FileResponse

from paper_agent import paths
from paper_agent.download import safe_dirname
from paper_agent.server import deps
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


@router.get("/papers/{sid}/file-status")
def api_file_status(sid: str, version: FileVersion = None, lib=Depends(deps.open_lib)) -> dict:
    try:
        path = _original_path(sid, lib)
    except HTTPException as exc:
        if exc.status_code == 404:
            return {"available": False, "file_type": None, "matches_version": False}
        raise
    return {"available": True, "file_type": path.suffix.lower()[1:],
            "matches_version": version is not None and file_digest(path) == version}


@router.get("/papers/{sid}/file")
def api_original_file(sid: str, version: FileVersion = None, lib=Depends(deps.open_lib)):
    path = _original_path(sid, lib)
    if version is not None and file_digest(path) != version:
        raise HTTPException(409, "原文件版本已变化，引用页码已失效")
    pdf = path.suffix.lower() == ".pdf"
    return FileResponse(path, media_type="application/pdf" if pdf else "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
                        filename=path.name, content_disposition_type="inline" if pdf else "attachment")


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


@router.post("/papers/upload", status_code=201)
def api_upload_paper(
    file: UploadFile = File(...),
    lib=Depends(deps.open_lib),
) -> dict:
    """上传本地 PDF/DOCX：内容哈希幂等，状态直达 downloaded（可再一键处理）。

    每次上传落在自己的临时子目录（防同名并发互覆、失败清理不伤他文件），
    导入完成即清理——import_local_file 已把内容复制进 papers/{sid}/。
    """
    return _receive_upload(file, lib)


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

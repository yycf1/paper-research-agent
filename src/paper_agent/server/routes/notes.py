"""个人笔记：CRUD + [[...]] 双向链接。"""

from __future__ import annotations

from typing import Literal

from fastapi import APIRouter, HTTPException, Query
from pydantic import BaseModel, Field

from paper_agent import paths
from paper_agent.notes import NoteStore
from paper_agent.server import deps

router = APIRouter()


def _note_store() -> NoteStore:
    return NoteStore(paths.data_dir(deps.load_config()) / "library.db")


class NoteCreate(BaseModel):
    title: str = Field(..., max_length=120)
    body: str = Field("", max_length=20000)
    paper_id: str | None = None


class NoteUpdate(BaseModel):
    title: str = Field(..., max_length=120)
    body: str = Field("", max_length=20000)


def _link_dict(link) -> dict:
    return {"kind": link.to_kind, "id": link.to_id,
            "title": link.to_title, "missing": link.to_missing}


def _note_dict(note, out_links) -> dict:
    return {"id": note.id, "title": note.title, "body": note.body,
            "paper_id": note.paper_id, "created_at": note.created_at,
            "updated_at": note.updated_at,
            "links": [_link_dict(l) for l in out_links]}


def _paper_titles(ids: list[str]) -> dict[str, str]:
    """批量取论文标题：全局笔记列表要显示每条笔记挂在哪篇论文下。"""
    unique = [sid for sid in dict.fromkeys(ids) if sid]
    if not unique:
        return {}
    lib = paths.library(deps.load_config())
    try:
        out: dict[str, str] = {}
        for sid in unique:
            rec = lib.get(sid)
            if rec:
                out[sid] = rec.paper.title
        return out
    finally:
        lib.close()


@router.get("/notes")
def api_notes(paper_id: str | None = None, q: str = "",
              limit: int = Query(200, le=500)) -> dict:
    """列出笔记；带 q 时按标题/正文搜索。paper_id 为空返回全部（含独立笔记）。"""
    store = _note_store()
    try:
        notes = store.search(q) if q.strip() else store.list(paper_id=paper_id, limit=limit)
        titles = _paper_titles([n.paper_id for n in notes if n.paper_id])
        return {
            "notes": [{**_note_dict(n, []), "paper_title": titles.get(n.paper_id)} for n in notes],
            "total": len(notes),
        }
    finally:
        store.close()


# 静态路径必须先于 /notes/{note_id} 定义，否则 {note_id} 会把 "backlinks" 吃掉
@router.get("/notes/backlinks")
def api_note_backlinks(kind: Literal["paper", "note"], id: str) -> dict:
    """反向链接：哪些笔记指向这篇论文 / 这条笔记。"""
    store = _note_store()
    try:
        return {"links": [{"note_id": l.from_note, "note_title": l.from_title,
                           "title": l.to_title, "missing": l.to_missing}
                          for l in store.backlinks(kind, id)]}
    finally:
        store.close()


@router.get("/notes/link-candidates")
def api_note_link_candidates(q: str = "", paper_id: str | None = None,
                             limit: int = Query(8, le=20)) -> dict:
    """编辑器输入 [[ 时的补全候选：论文优先，再是自己的笔记。"""
    store = _note_store()
    try:
        return {
            "papers": [{"kind": "paper", "id": sid, "title": title, "status": status}
                       for sid, title, status in store.search_papers(q, limit, paper_id)],
            "notes": [{"kind": "note", "id": n.id, "title": n.title}
                      for n in store.search(q, limit)],
        }
    finally:
        store.close()


@router.get("/notes/{note_id}")
def api_note(note_id: str) -> dict:
    store = _note_store()
    try:
        note = store.get(note_id)
        if not note:
            raise HTTPException(404, f"未找到笔记：{note_id}")
        return {"note": _note_dict(note, store.links_of(note_id))}
    finally:
        store.close()


@router.post("/notes", status_code=201)
def api_create_note(req: NoteCreate) -> dict:
    title = req.title.strip()
    if not title:
        raise HTTPException(400, "笔记标题不能为空")
    if req.paper_id:
        lib = paths.library(deps.load_config())
        try:
            if not lib.get(req.paper_id):
                raise HTTPException(400, f"论文不存在：{req.paper_id}")
        finally:
            lib.close()
    store = _note_store()
    try:
        note = store.create(title, req.body, paper_id=req.paper_id)
        return {"note": _note_dict(note, store.links_of(note.id))}
    finally:
        store.close()


@router.put("/notes/{note_id}")
def api_update_note(note_id: str, req: NoteUpdate) -> dict:
    title = req.title.strip()
    if not title:
        raise HTTPException(400, "笔记标题不能为空")
    store = _note_store()
    try:
        if not store.get(note_id):
            raise HTTPException(404, f"未找到笔记：{note_id}")
        note = store.update(note_id, title, req.body)
        return {"note": _note_dict(note, store.links_of(note_id))}
    finally:
        store.close()


@router.delete("/notes/{note_id}")
def api_delete_note(note_id: str) -> dict:
    store = _note_store()
    try:
        if not store.get(note_id):
            raise HTTPException(404, f"未找到笔记：{note_id}")
        store.delete(note_id)
        return {"ok": True}
    finally:
        store.close()

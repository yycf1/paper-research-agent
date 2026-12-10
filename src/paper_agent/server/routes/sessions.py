"""会话管理：/sessions CRUD。"""

from __future__ import annotations

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, Field

from paper_agent import paths
from paper_agent.chatstore import ChatStore
from paper_agent.server import deps

router = APIRouter()


def _chat_store() -> ChatStore:
    return ChatStore(paths.data_dir(deps.load_config()) / "library.db")


@router.get("/sessions")
def api_sessions() -> dict:
    store = _chat_store()
    try:
        return {"sessions": store.list_sessions()}
    finally:
        store.close()


class SessionCreate(BaseModel):
    title: str = Field("新对话", max_length=60)


@router.post("/sessions", status_code=201)
def api_create_session(req: SessionCreate) -> dict:
    store = _chat_store()
    try:
        sid = store.create_session(title=req.title)
        return {"id": sid, "title": req.title[:30], "message_count": 0}
    finally:
        store.close()


@router.get("/sessions/{sid}/messages")
def api_session_messages(sid: str) -> dict:
    store = _chat_store()
    try:
        if not any(s["id"] == sid for s in store.list_sessions()):
            raise HTTPException(404, f"未找到会话：{sid}")
        return {"session_id": sid, "paper_ids": store.get_scope(sid), "messages": store.get_messages(sid)}
    finally:
        store.close()


@router.delete("/sessions/{sid}")
def api_delete_session(sid: str) -> dict:
    store = _chat_store()
    try:
        if not store.delete_session(sid):
            raise HTTPException(404, f"未找到会话：{sid}")
        return {"ok": True}
    finally:
        store.close()

"""v4 流式 SSE 路由：统一智能分层流式 Agent（/agent/stream）与多源文献拓荒流（/discover/stream）。"""

from __future__ import annotations

import json
from typing import Any, Literal

from fastapi import APIRouter, HTTPException
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field

from paper_agent import paths
from paper_agent.agent.stream_agent import stream_agent_turn
from paper_agent.chatstore import ChatStore
from paper_agent.server import deps
from paper_agent.services.discovery_agent import (
    DiscoverMode,
    DiscoverSort,
    score_candidates_batch,
    stream_discovery_agent,
)

router = APIRouter()


class SelectedQuoteIn(BaseModel):
    paper_id: str
    page: int = Field(1, ge=1)
    quote: str = Field(min_length=1, max_length=4000)
    bbox: list[dict[str, float]] = []


class AgentStreamRequest(BaseModel):
    message: str = Field(min_length=1, max_length=4000)
    session_id: str | None = None
    project_id: str | None = None
    paper_ids: list[str] | None = Field(None, max_length=12)
    model: str | None = Field(None, max_length=160)
    mode: Literal["auto", "reader", "project"] = "auto"
    selected_quote: SelectedQuoteIn | None = None


class DiscoverStreamRequest(BaseModel):
    query: str = Field(min_length=1, max_length=500)
    project_id: str | None = None
    sources: list[str] | None = None
    year_from: int | None = Field(None, ge=1950, le=2030)
    year_to: int | None = Field(None, ge=1950, le=2030)
    author: str | None = Field(None, max_length=120)
    field: Literal["all", "title", "abstract"] = "all"
    sort: DiscoverSort = "relevance"
    mode: DiscoverMode = "ai"
    page: int = Field(1, ge=1, le=20)
    max_per_source: int | None = Field(None, ge=1, le=100)
    max_total: int | None = Field(None, ge=10, le=300)
    oa_only: bool = False
    model: str | None = Field(None, max_length=160)


class DiscoverScoreCandidate(BaseModel):
    source_id: str
    source: str = ""
    title: str
    abstract: str = ""
    year: int | None = None
    citations: int | None = None
    venue: str = ""
    pdf_urls: list[str] = []


class DiscoverScoreRequest(BaseModel):
    query: str = Field(min_length=1, max_length=500)
    candidates: list[DiscoverScoreCandidate] = Field(min_length=1, max_length=60)
    model: str | None = Field(None, max_length=160)


def _sse(payload: dict[str, Any]) -> str:
    return f"data: {json.dumps(payload, ensure_ascii=False)}\n\n"


def _compact_note_actions(actions: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """持久化到会话详情时去掉重复的完整 notebook 副本，保留撤销快照与卡片摘要字段。"""
    out: list[dict[str, Any]] = []
    for act in actions:
        item = {k: v for k, v in act.items() if k != "notebook"}
        if isinstance(item.get("previous_content"), str) and len(item["previous_content"]) > 60000:
            item["previous_content"] = item["previous_content"][:60000]
        out.append(item)
    return out


@router.get("/agent/sessions")
def api_agent_sessions(project_id: str | None = None, paper_id: str | None = None) -> dict:
    """列出历史对话会话，可按课题或单篇论文过滤。"""
    cfg = deps.load_config()
    store = ChatStore(paths.data_dir(cfg) / "library.db")
    try:
        sessions = store.list_sessions()
        out = []
        for s in sessions:
            if int(s.get("message_count") or 0) <= 0:
                continue
            msgs = store.get_messages(s["id"])
            meta = {}
            for m in reversed(msgs):
                if m.get("details"):
                    meta = m["details"]
                    break
            s_proj = meta.get("project_id")
            s_pids = store.get_scope(s["id"]) or meta.get("paper_ids") or []
            if project_id and s_proj != project_id:
                continue
            if paper_id and s_pids != [paper_id]:
                continue
            out.append({
                **s,
                "project_id": s_proj,
                "paper_ids": s_pids,
                "model": meta.get("model"),
            })
        return {"sessions": out}
    finally:
        store.close()


@router.post("/agent/stream")
def api_agent_stream(req: AgentStreamRequest):
    """统一流式 Function-Calling Agent（SSE）：首字 1–2s、智能分层作答、可视化步骤时间轴、模型过期拦截。"""
    cfg = deps.load_config()
    db_path = paths.data_dir(cfg) / "library.db"

    store = ChatStore(db_path)
    try:
        sid = req.session_id
        if sid is not None and not any(s["id"] == sid for s in store.list_sessions()):
            raise HTTPException(404, "未找到该对话会话")
        prior_msgs = store.get_messages(sid) if sid else []
        history = [
            {"role": m["role"], "content": m["content"]}
            for m in prior_msgs[-10:]
            if m.get("role") in ("user", "assistant") and m.get("content")
        ]
    finally:
        store.close()

    def _event_stream():
        lib = paths.library(cfg)
        chat_store = ChatStore(db_path)
        current_sid = sid
        created_here = False
        saved = False
        streamed_chunks: list[str] = []
        latest_citations: list[dict[str, Any]] = []
        latest_steps: list[dict[str, Any]] = []
        latest_discovery: dict[str, Any] | None = None
        latest_comparison: dict[str, Any] | None = None
        latest_note_actions: list[dict[str, Any]] = []
        try:
            if current_sid is None:
                current_sid = chat_store.create_session(title=req.message[:30])
                created_here = True
            if req.paper_ids:
                chat_store.set_scope(current_sid, req.paper_ids)

            yield _sse({"type": "session", "session_id": current_sid})

            for ev in stream_agent_turn(
                message=req.message,
                lib=lib,
                cfg=cfg,
                history=history,
                project_id=req.project_id,
                paper_ids=req.paper_ids,
                model_override=req.model,
                selected_quote=req.selected_quote.model_dump() if req.selected_quote else None,
                mode=req.mode,
            ):
                ev_type = ev.get("type")
                if ev_type == "token":
                    delta = str(ev.get("delta") or "")
                    if delta:
                        streamed_chunks.append(delta)
                    yield _sse(ev)
                elif ev_type == "citations":
                    latest_citations = list(ev.get("citations") or [])
                    yield _sse(ev)
                elif ev_type == "discovery":
                    latest_discovery = ev.get("discovery")
                    yield _sse(ev)
                elif ev_type == "comparison":
                    latest_comparison = ev.get("comparison")
                    yield _sse(ev)
                elif ev_type == "note_action":
                    act = ev.get("action")
                    if isinstance(act, dict):
                        latest_note_actions.append(act)
                    yield _sse(ev)
                elif ev_type in ("step_end", "step_done"):
                    latest_steps.append({
                        "step_id": ev.get("step_id"),
                        "tool": ev.get("tool"),
                        "label": ev.get("label") or ev.get("tool") or "",
                        "status": ev.get("status") or "ok",
                        "summary": ev.get("summary") or "",
                        "duration_ms": ev.get("duration_ms") or 0,
                    })
                    yield _sse(ev)
                elif ev_type == "done":
                    details = {
                        "paper_ids": req.paper_ids,
                        "project_id": req.project_id,
                        "action": "agent_v4",
                        "model": ev.get("model"),
                        "steps": ev.get("steps") or latest_steps,
                        "usage": ev.get("usage") or {},
                        "elapsed_ms": ev.get("elapsed_ms", 0),
                        "discovery": ev.get("discovery") or latest_discovery,
                        "comparison": ev.get("comparison") or latest_comparison,
                        "note_actions": _compact_note_actions(ev.get("note_actions") or latest_note_actions),
                        "selected_quote": req.selected_quote.model_dump() if req.selected_quote else None,
                    }
                    msg_id = chat_store.append_turn(
                        current_sid,
                        req.message,
                        {
                            "content": ev.get("answer") or "".join(streamed_chunks),
                            "intent": "agent",
                            "understanding": "",
                            "notes": [],
                            "sources": ev.get("citations") or latest_citations,
                        },
                        details=details,
                    )
                    saved = True
                    yield _sse({**ev, "session_id": current_sid, "message_id": msg_id})
                else:
                    yield _sse(ev)
        finally:
            try:
                if not saved and current_sid:
                    partial = "".join(streamed_chunks).strip()
                    if partial or latest_comparison or latest_discovery or latest_note_actions:
                        chat_store.append_turn(
                            current_sid,
                            req.message,
                            {
                                "content": partial,
                                "intent": "agent",
                                "understanding": "",
                                "notes": [],
                                "sources": latest_citations,
                            },
                            details={
                                "paper_ids": req.paper_ids,
                                "project_id": req.project_id,
                                "action": "agent_v4",
                                "model": req.model,
                                "steps": latest_steps,
                                "discovery": latest_discovery,
                                "comparison": latest_comparison,
                                "note_actions": _compact_note_actions(latest_note_actions),
                                "interrupted": True,
                                "selected_quote": req.selected_quote.model_dump() if req.selected_quote else None,
                            },
                        )
                    elif created_here:
                        # 未生成任何有效回复即中断（如 model_error 或首字前取消），清理 0 消息空会话
                        chat_store.delete_session(current_sid)
            finally:
                chat_store.close()
                lib.close()

    return StreamingResponse(
        _event_stream(),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )


@router.post("/discover/stream")
def api_discover_stream(req: DiscoverStreamRequest):
    """多源文献检索与 AI 智能拓荒流式接口（SSE）：支持双模式、增量结果推送、排序与分页。"""
    cfg = deps.load_config()

    def _event_stream():
        lib = paths.library(cfg)
        try:
            for ev in stream_discovery_agent(
                req.query,
                lib=lib,
                cfg=cfg,
                project_id=req.project_id,
                sources=req.sources,
                year_from=req.year_from,
                year_to=req.year_to,
                author=req.author,
                field=req.field,
                sort=req.sort,
                mode=req.mode,
                page=req.page,
                max_per_source=req.max_per_source,
                max_total=req.max_total,
                oa_only=req.oa_only,
                model_override=req.model,
            ):
                yield _sse(ev)
        finally:
            lib.close()

    return StreamingResponse(
        _event_stream(),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )


@router.post("/discover/score")
def api_discover_score(req: DiscoverScoreRequest) -> dict:
    """按需对已召回的论文列表运行 AI 相关性初筛评分与一句话中文推荐理由。"""
    cfg = deps.load_config()
    return score_candidates_batch(
        req.query,
        [c.model_dump() for c in req.candidates],
        cfg=cfg,
        model_override=req.model,
    )

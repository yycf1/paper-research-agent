"""Agent 任务（M16）：提交、历史、SSE 步骤流、HITL 确认门与只读演示回放。"""

from __future__ import annotations

import json
from pathlib import Path

from fastapi import APIRouter, Depends, HTTPException
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field

from paper_agent import paths
from paper_agent.chatstore import ChatStore
from paper_agent.server import agent_jobs, deps
from paper_agent.server.routes.chat import conversation_history

router = APIRouter()


class AgentTaskRequest(BaseModel):
    task: str = Field(min_length=1, max_length=2000)
    max_steps: int | None = Field(None, ge=1, le=50)
    token_budget: int | None = Field(None, ge=1000)
    anchor_source_id: str | None = Field(None, max_length=100)  # M26：锚定论文（防续任务漂移）
    allowed_paper_ids: list[str] | None = Field(None, min_length=1, max_length=6)
    acceptance: list[dict] | None = Field(None, max_length=12)
    session_id: str | None = None


@router.post("/agent/tasks", status_code=202)
def api_agent_submit(req: AgentTaskRequest, lib=Depends(deps.open_lib)) -> dict:
    """提交 Agent 任务：立即返回任务 id，步骤经 SSE / 轮询可见。

    任务 id 预生成并编入轨迹文件名（时间戳-id.jsonl）：注册表在内存里，
    服务重启后 GET /agent/tasks/{id} 与历史列表靠文件名关联回读轨迹。
    anchor_source_id 给出时校验论文存在（404/400 由 resolve_sid 决断），
    循环层注入锚定约束、执行器收紧工具作用域。
    """
    from paper_agent.agent.scope import PaperScope
    from paper_agent.agent.verification import validate_contract

    try:
        acceptance = validate_contract(req.acceptance)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    cfg = deps.load_config()
    requested_ids = req.allowed_paper_ids
    prior = []
    if req.session_id is not None:
        store = ChatStore(paths.data_dir(cfg) / "library.db")
        try:
            if not any(s["id"] == req.session_id for s in store.list_sessions()):
                raise HTTPException(404, "关联的对话不存在")
            if "allowed_paper_ids" not in req.model_fields_set and not req.anchor_source_id:
                requested_ids = store.get_scope(req.session_id)
            prior = store.get_messages(req.session_id)
        finally:
            store.close()
    anchor = None
    if (req.anchor_source_id or "").strip():
        anchor = deps.resolve_sid(req.anchor_source_id.strip(), lib)

    try:
        scope = PaperScope(lib, anchor=anchor, allowed_paper_ids=requested_ids)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    state = agent_jobs.submit_web(
        req.task,
        cfg=cfg,
        max_steps=req.max_steps,
        token_budget=req.token_budget,
        anchor=anchor,
        allowed_paper_ids=list(scope.allowed) if scope.allowed is not None else None,
        acceptance=acceptance,
        history=conversation_history(prior, list(scope.allowed) if scope.allowed is not None else None),
    )
    task = state.to_dict(with_steps=False)
    if req.session_id is not None:
        store = ChatStore(paths.data_dir(cfg) / "library.db")
        try:
            ids = list(scope.allowed) if scope.allowed is not None else None
            store.set_scope(req.session_id, ids)
            store.append_message(req.session_id, role="user", content=req.task,
                                 details={"paper_ids": ids, "action": "execute"})
            store.append_message(req.session_id, role="assistant", content="已提交执行操作。",
                                 intent="agent", details={"task_id": task["id"], "paper_ids": ids, "action": "execute"})
        finally:
            store.close()
    return task


@router.get("/agent/demos")
def api_agent_demos() -> dict:
    """Read-only recorded runs shipped with the project, never execute a replay."""
    path = Path(__file__).resolve().parents[4] / "eval" / "agent_demos.json"
    if not path.is_file():
        return {"demos": []}
    try:
        return {"demos": json.loads(path.read_text(encoding="utf-8"))["demos"]}
    except (OSError, ValueError, KeyError):
        raise HTTPException(503, "演示记录暂不可读，请重新生成记录")


@router.get("/agent/tasks")
def api_agent_tasks() -> dict:
    """任务历史：内存注册表（含进行中）+ 磁盘轨迹回读，按 id 去重，新→旧。"""
    cfg = deps.load_config()
    out: list[dict] = []
    seen: set[str] = set()
    for s in agent_jobs.registry.list_tasks():
        d = s.to_dict(with_steps=False)
        d["live"] = True
        d["ts"] = s.started_at
        out.append(d)
        seen.add(s.id)
    trace_dir = paths.data_dir(cfg) / "traces" / "web"
    if trace_dir.is_dir():
        files = sorted(trace_dir.glob("*.jsonl"), key=lambda p: p.stat().st_mtime, reverse=True)
        for p in files:
            d = agent_jobs.history_task(p, with_steps=False)
            if d and d["id"] not in seen:
                d["live"] = False
                out.append(d)
    return {"tasks": out}


@router.get("/agent/tasks/{task_id}")
def api_agent_task(task_id: str) -> dict:
    d = agent_jobs.task_view(task_id, with_steps=True)
    if d is None:
        raise HTTPException(404, f"未找到 Agent 任务：{task_id}（或服务已重启且无轨迹）")
    return d


@router.delete("/agent/tasks/{task_id}")
def api_agent_delete_task(task_id: str) -> dict:
    """删除一条任务记录：内存条目 + 磁盘轨迹一并移除。

    running / waiting_confirm 拒绝删除——先等结束或拒绝确认门；已结束的
    任务删除后轨迹不可恢复。
    """
    state = agent_jobs.registry.get(task_id)
    if state is not None and state.status in ("running", "waiting_confirm"):
        raise HTTPException(409, "任务正在进行中，结束后才能删除")
    result = agent_jobs.delete_task(task_id)
    if not result["removed"] and not result["trace_removed"]:
        raise HTTPException(404, f"未找到 Agent 任务：{task_id}")
    return {"ok": True, "trace_removed": result["trace_removed"]}


@router.get("/agent/tasks/{task_id}/events")
async def api_agent_events(task_id: str):
    """SSE 步骤事件流：替代 1.2s 轮询——同进程读共享状态对象，增量推送。"""
    import asyncio

    state = agent_jobs.registry.get(task_id)
    if state is None:
        raise HTTPException(404, f"未找到 Agent 任务：{task_id}（或服务已重启）")

    def _sse(obj: dict) -> str:
        return f"data: {json.dumps(obj, ensure_ascii=False)}\n\n"

    async def gen():
        yield _sse({"type": "snapshot", **state.to_dict()})
        sent = len(state.steps)
        last_status = state.status
        last_calls = state.telemetry.get('call_count', 0)
        while True:
            if len(state.steps) > sent:
                for st in state.steps[sent:]:
                    yield _sse({"type": "step", "step": st})
                sent = len(state.steps)
            if state.status != last_status or state.telemetry.get('call_count', 0) != last_calls:
                last_status = state.status
                last_calls = state.telemetry.get('call_count', 0)
                yield _sse({"type": "status", "state": state.to_dict(with_steps=False)})
            if state.status in ("done", "error"):
                break
            await asyncio.sleep(0.4)
        yield _sse({"type": "end"})

    return StreamingResponse(
        gen(),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )


class AgentConfirmRequest(BaseModel):
    approve: bool


@router.post("/agent/tasks/{task_id}/confirm")
def api_agent_confirm(task_id: str, req: AgentConfirmRequest) -> dict:
    """对等待中的确认门决断（放行/拒绝）；任务不处于等待态返回 409。"""
    ok = agent_jobs.registry.decide(task_id, req.approve)
    if not ok:
        raise HTTPException(409, "任务不在等待确认状态（可能已完成、超时或 id 不存在）")
    return {"ok": True}

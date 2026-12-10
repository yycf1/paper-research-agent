"""研究对话：/ask 单问、/compare 比较、/chat 会话消息与 /explore 方向引导。"""

from __future__ import annotations

import json
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field

from paper_agent import paths
from paper_agent.chatstore import ChatStore
from paper_agent.observability import CallLedger, call_stage, task_observation
from paper_agent.rag.qa import sources_from_hits
from paper_agent.server import agent_jobs, deps
from paper_agent.services.assistant import AssistantReply
from paper_agent.services.intent import fast_path_intent

from .research_actions import confirm_reproduction, save_search_selection
from .research_turn import ResearchTurn

router = APIRouter()


class AskRequest(BaseModel):
    question: str = Field(min_length=1, max_length=2000)
    paper_id: str | None = None
    paper_ids: list[str] | None = Field(None, min_length=1, max_length=6)
    k: int = Field(8, ge=1, le=20)


@router.post("/ask")
def api_ask(req: AskRequest, lib=Depends(deps.open_lib)) -> dict:
    from paper_agent.agent.scope import PaperScope

    try:
        ids = PaperScope(lib).query_ids(req.model_dump(exclude_none=True))
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    scope = {"paper_ids": list(ids)} if ids is not None else {}
    # Explicit catalogue requests do not require a fulltext index. Keep the UI-selected scope.
    direct = fast_path_intent(req.question)
    if direct and direct['intent'] in ('catalogue', 'status', 'help'):
        reply = deps.handle_message(req.question, lib=lib,
                                    retriever=deps.retriever() if direct.get('catalogue', {}).get('operation') == 'methods' else None,
                                    params={}, cfg=deps.load_config(), allow_ingest=False,
                                    paper_ids=list(ids) if ids is not None else None, route=direct)
        return {'answer': reply.reply, 'sources': reply.sources, 'answer_status': reply.answer_status or direct['intent'],
                'notes': reply.notes, 'telemetry': reply.telemetry, 'routing': reply.routing}
    retriever = deps.retriever()
    if retriever.store.count() == 0:
        raise HTTPException(400, "向量库为空：先检索并处理论文建立索引")
    trace = {}
    try:
        answer, hits = deps.answer_question(
            req.question, retriever=retriever, k=req.k, trace=trace, **scope
        )
    except RuntimeError as exc:
        raise HTTPException(503, str(exc)) from exc
    return {"answer": answer, "sources": sources_from_hits(hits),
            "answer_status": trace.get("answer_status"), "citation_check": trace.get("citation_check"),
            "telemetry": trace.get("telemetry", {}),
            "retrieval_notes": trace.get("retrieval", {}).get("notes", [])}


class CompareRequest(BaseModel):
    topic: str = Field(min_length=1, max_length=500)
    paper_ids: list[str] = Field(min_length=2, max_length=6)
    k_per_paper: int = Field(3, ge=1, le=5)


@router.post("/compare")
def api_compare(req: CompareRequest, lib=Depends(deps.open_lib)) -> dict:
    try:
        return deps.run_compare(req.topic, req.paper_ids, lib=lib,
                                retriever=deps.retriever(), cfg=deps.load_config())
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    except RuntimeError as exc:
        raise HTTPException(503, str(exc)) from exc


def conversation_history(messages: list[dict], ids: list[str] | None) -> list[tuple[str, str]]:
    """会话近几轮 (问题, 回答)；执行任务的回答从任务视图回填当前结果。"""
    pairs = []
    for question, answer in zip(messages, messages[1:]):
        if question["role"] != "user" or answer["role"] != "assistant":
            continue
        details = answer.get("details", {})
        saved_ids = details.get("paper_ids")
        if (saved_ids is None) != (ids is None) or set(saved_ids or []) != set(ids or []):
            continue
        pairs.append((question, answer))
    history = []
    for question, answer in pairs[-3:]:
        details = answer.get("details", {})
        content = answer["content"]
        if comparison := details.get("comparison"):
            content += "\n" + json.dumps([
                {"title": paper["title"], "fields": {
                    key: [fact.get("normalized_value") for fact in facts]
                    for key, facts in paper.get("field_evidence", {}).get("fields", {}).items()
                }} for paper in comparison.get("papers", [])
            ], ensure_ascii=False)
        if task_id := details.get("task_id"):
            task = agent_jobs.task_view(task_id, with_steps=False)
            content = (task.get("answer") or task.get("error") or "操作尚未结束") if task else "关联的执行记录暂不可用"
        history.append((question["content"][:2000], content[:6000]))
    return history


class ChatRequest(BaseModel):
    message: str = Field(min_length=1, max_length=2000)
    session_id: str | None = None
    action: Literal["chat", "compare", "auto"] = "chat"
    # Omitted: continue the saved scope. Explicit null: return to the whole library.
    paper_ids: list[str] | None = Field(None, min_length=1, max_length=6)
    resume_message_id: int | None = Field(None, gt=0)


def _compare_reply(message: str, ids: list[str], lib, cfg: dict) -> tuple[AssistantReply, dict]:
    try:
        comparison = deps.run_compare(message, ids, lib=lib, retriever=deps.retriever(), cfg=cfg)
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    except RuntimeError as exc:
        raise HTTPException(503, str(exc)) from exc
    pairs = (comparison.get("comparability") or {}).get("pairs", [])
    metrics = [metric for pair in pairs for metric in pair.get("metrics", [])]
    if not metrics:
        summary = "现有资料不足以核对指标是否可比。可展开实验字段，查看各篇已找到的依据。"
    elif any(m.get("different_conditions") for m in metrics):
        summary = "已找到实验条件差异。请结合数据集、划分和指标定义解读结果，避免直接按数值排名。"
    elif any(m.get("missing_conditions") for m in metrics):
        summary = "部分实验条件缺失，可比性仍待核对。"
    else:
        summary = "已核对现有资料记录的实验条件。请展开证据检查这些条件是否足以支持比较。"
    return AssistantReply("compare", summary), comparison


def _message_response(sid: str, message_id: int, reply: AssistantReply, details: dict) -> dict:
    return {
        "session_id": sid, "message_id": message_id, "intent": reply.intent, "routing": reply.routing,
        "reply": reply.reply, "understanding": reply.understanding, "notes": reply.notes,
        "new_papers": [deps.record_to_dict(r) for r in reply.new_papers], "sources": reply.sources, "comparison": None,
        **details,
    }


@router.post("/chat")
def api_chat(req: ChatRequest, lib=Depends(deps.open_lib)) -> dict:
    from paper_agent.agent.scope import PaperScope

    cfg = deps.load_config()
    p = cfg.get("pipeline", {}) or {}
    params = {
        "max_per_source": 10,
        "year_from": p.get("year_from"),
        "top_n": p.get("top_n", 5),
        "download_budget": p.get("download_budget", 10),
    }
    store = ChatStore(paths.data_dir(cfg) / "library.db")
    try:
        sid = req.session_id
        if sid is not None and not any(s["id"] == sid for s in store.list_sessions()):
            raise HTTPException(404, f"未找到会话：{sid}（可能已删除）")
        previous_scope = store.get_scope(sid) if sid else None
        requested_scope = req.paper_ids if "paper_ids" in req.model_fields_set else previous_scope
        try:
            allowed = PaperScope(lib, allowed_paper_ids=requested_scope).allowed
            ids = list(allowed) if allowed is not None else None
            if req.action == "compare" and (ids is None or len(ids) < 2):
                raise ValueError("请先选择 2～6 篇不同论文进行比较")
            if req.action == "compare" and len(req.message) > 500:
                raise ValueError("比较问题最多 500 字")
        except ValueError as exc:
            raise HTTPException(400, str(exc)) from exc
        prior = store.get_messages(sid) if sid else []
        history = conversation_history(prior, ids)
        ledger = CallLedger()
        if req.resume_message_id is not None:
            pair = next(((q, a) for q, a in zip(prior, prior[1:])
                         if a["id"] == req.resume_message_id and a["role"] == "assistant"
                         and q["role"] == "user" and a["details"].get("needs_papers")), None)
            if pair is None:
                raise HTTPException(409, "这条消息已完成或无法继续")
            if ids is None or len(ids) < 2:
                raise HTTPException(400, "请先选择 2～6 篇不同论文进行比较")
            question, waiting = pair
            with task_observation(ledger, cfg):
                reply, details = ResearchTurn(lib, cfg, ids).run(question["content"], history, prior,
                                                               resume=True)
                if "comparison" not in details:
                    raise HTTPException(503, " ".join([reply.reply, *reply.notes]))
                details.update(paper_ids=ids, action="compare", telemetry=ledger.summary(),
                               answer_status=reply.answer_status)
            if not store.complete_comparison(sid, question["id"], waiting["id"], reply.reply, details,
                                             sources=reply.sources, notes=reply.notes):
                raise HTTPException(409, "这条比较已完成，请刷新对话")
            return _message_response(sid, waiting["id"], reply, details)

        effective = req.action
        details: dict = {}
        with task_observation(ledger, cfg):
            if req.action == "auto":
                reply, details = ResearchTurn(lib, cfg, ids).run(req.message, history, prior)
                effective = reply.intent
            elif req.action == "compare":
                with call_stage("comparison.retrieve"):
                    reply, details["comparison"] = _compare_reply(req.message, ids, lib, cfg)
            else:
                reply = deps.handle_message(
                    req.message, lib=lib, retriever=deps.retriever(), params=params, cfg=cfg,
                    history=history, allow_ingest=False, paper_ids=ids,
                )
            details.update({"paper_ids": ids, "action": effective, "telemetry": reply.telemetry or ledger.summary(),
                            "answer_status": reply.answer_status})

        if sid is None:
            sid = store.create_session(title=req.message)
        try:
            message_id = store.append_turn(sid, req.message, {"content": reply.reply, "intent": reply.intent,
                                           "understanding": reply.understanding, "notes": reply.notes,
                                           "sources": reply.sources}, details=details)
        except KeyError as exc:
            raise HTTPException(404, "会话已删除") from exc
        return _message_response(sid, message_id, reply, details)
    finally:
        store.close()


class SaveSearchRequest(BaseModel):
    paper_ids: list[str] = Field(min_length=1, max_length=12)


@router.post("/chat/{sid}/messages/{message_id}/save-papers")
def api_save_search(sid: str, message_id: int, req: SaveSearchRequest, lib=Depends(deps.open_lib)) -> dict:
    ChatStore(lib.db_path).close()
    return save_search_selection(lib, sid, message_id, req.paper_ids)


@router.post("/chat/{sid}/messages/{message_id}/confirm-reproduction")
def api_confirm_reproduction(sid: str, message_id: int, lib=Depends(deps.open_lib)) -> dict:
    return confirm_reproduction(lib, sid, message_id, deps.load_config())


@router.get("/explore")
def api_explore(lib=Depends(deps.open_lib)) -> dict:
    return {"directions": deps.suggest_directions(lib)}

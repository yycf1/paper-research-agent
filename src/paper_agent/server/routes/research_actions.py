"""Scoped comparison and approval-bound literature search for research chat."""

from __future__ import annotations

from dataclasses import asdict
import json

from fastapi import HTTPException

from paper_agent.models import Paper
from paper_agent.server import agent_jobs, deps

_MAX_PREVIEW = 12
def search_preview(query: str, *, count: int, year_from: int | None, saving: bool,
                   lib, cfg: dict) -> tuple[dict, str, list[str]]:
    preview = deps.search_sources(query, lib=lib, cfg=cfg, raw=True, max_results=max(5, count),
                                  year_from=year_from)
    papers = sorted(preview.candidates, key=lambda c: bool(c.duplicate_of)) if saving else preview.candidates
    candidates = [{"paper": asdict(c.paper), "duplicate_of": c.duplicate_of} for c in papers[:_MAX_PREVIEW]]
    recommended = [row["paper"]["source_id"] for row in candidates if not row["duplicate_of"]][:count] if saving else []
    if not candidates:
        text = "本轮未获得论文候选，部分检索源暂不可用。" if preview.degraded_sources else "没有找到匹配的论文。"
    elif saving and recommended:
        text = f"已找到 {len(candidates)} 篇候选论文。请核对拟保存的论文，确认后再入库。"
    elif saving:
        text = f"已找到 {len(candidates)} 篇候选论文，展示的论文均已在库中。"
    else:
        text = f"已找到 {len(candidates)} 篇候选论文。"
    return {"candidates": candidates, "recommended_ids": recommended}, text, preview.notes[:6]


def save_search_selection(lib, sid: str, message_id: int, ids: list[str]) -> dict:
    """Commit literature and its receipt together on the library connection."""
    selected_ids = list(dict.fromkeys(ids))
    with lib.conn:
        lib.conn.execute("BEGIN IMMEDIATE")
        row = lib.conn.execute(
            "SELECT details FROM chat_messages WHERE session_id=? AND id=? AND role='assistant'",
            (sid, message_id),
        ).fetchone()
        if row is None:
            raise HTTPException(404, "找不到这条研究助手消息")
        details = json.loads(row["details"] or "{}")
        preview = details.get("search_preview")
        if not preview:
            raise HTTPException(409, "这条消息没有可保存的检索结果")
        previous = preview.get("receipt")
        if previous:
            if set(selected_ids) == set(previous["selected_ids"]):
                return previous
            raise HTTPException(409, "这条检索结果已经确认保存")
        allowed = {entry["paper"]["source_id"]: entry["paper"]
                   for entry in preview["candidates"] if not entry["duplicate_of"]}
        if any(paper_id not in allowed for paper_id in selected_ids):
            raise HTTPException(400, "只能保存这条消息中仍可选择的论文")
        receipt = {"selected_ids": selected_ids, "saved": [], "existing": [], "failed": []}
        for paper_id in selected_ids:
            paper = Paper(**allowed[paper_id])
            item = {"title": paper.title, "source_id": paper.source_id}
            try:
                result = deps.ingest_papers([paper], lib=lib, commit=False)
            except ValueError as exc:
                receipt["failed"].append({**item, "reason": str(exc)})
                continue
            item["source_id"] = result.selected_ids[0]
            receipt["saved" if result.new_papers else "existing"].append(item)
        preview["receipt"] = receipt
        lib.conn.execute("UPDATE chat_messages SET details=? WHERE session_id=? AND id=?",
                         (json.dumps(details, ensure_ascii=False), sid, message_id))
    return receipt


def confirm_reproduction(lib, sid: str, message_id: int, cfg: dict) -> dict:
    """Submit the stored user request exactly once for the previewed paper."""
    with lib.conn:
        lib.conn.execute("BEGIN IMMEDIATE")
        row = lib.conn.execute(
            "SELECT details FROM chat_messages WHERE session_id=? AND id=? AND role='assistant'",
            (sid, message_id),
        ).fetchone()
        if row is None:
            raise HTTPException(404, "找不到这条研究助手消息")
        details = json.loads(row["details"] or "{}")
        if details.get("task_id"):
            return {"task_id": details["task_id"]}
        preview = details.get("repro_preview")
        if not preview:
            raise HTTPException(409, "这条消息没有待确认的复现任务")
        paper_id = preview["paper_id"]
        if details.get("paper_ids") != [paper_id] or lib.get(paper_id) is None:
            raise HTTPException(409, "待复现的论文已不可用")
        question = lib.conn.execute(
            "SELECT content FROM chat_messages WHERE session_id=? AND id<? AND role='user' ORDER BY id DESC LIMIT 1",
            (sid, message_id),
        ).fetchone()
        if question is None:
            raise HTTPException(409, "找不到原始复现请求")
        try:
            task = agent_jobs.submit_web(question["content"], cfg=cfg, anchor=paper_id, allowed_paper_ids=[paper_id])
        except Exception as exc:
            raise HTTPException(503, "复现任务提交失败") from exc
        details["task_id"] = task.id
        lib.conn.execute("UPDATE chat_messages SET details=? WHERE session_id=? AND id=?",
                         (json.dumps(details, ensure_ascii=False), sid, message_id))
    return {"task_id": task.id}

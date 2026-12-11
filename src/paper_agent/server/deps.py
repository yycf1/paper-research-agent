"""server 层共享依赖与外部服务门面。

两个职责：
1. 请求级依赖与序列化（open_lib / retriever / resolve_sid / record_to_dict）；
2. 配置加载与外部服务的门面——路由模块一律以 ``deps.<name>()`` 属性访问调用
   （而不是 from-import 拷贝绑定），这样测试只在本模块打猴补丁即可影响全部
   路由，也是拆分 routes 后统一的可测性缝隙。
"""

from __future__ import annotations

from pathlib import Path
from typing import Iterator

from fastapi import HTTPException

from paper_agent import paths
from paper_agent.config import load_config
from paper_agent.graph.pipeline import run_pipeline
from paper_agent.library import Library, PaperRecord
from paper_agent.llm import test_endpoint
from paper_agent.models import Paper
from paper_agent.rag.qa import Retriever, answer_question
from paper_agent.rag.vectorstore import VectorStore
from paper_agent.services.acquisition import download_selected_papers
from paper_agent.services.assistant import handle_message, suggest_directions
from paper_agent.services.comparison import run_compare
from paper_agent.services.download_policy import cooldown_remaining, needs_manual_supplement
from paper_agent.services.library_ops import (
    attach_fulltext,
    delete_paper,
    fulltext_mismatch_warning,
    import_local_file,
)
from paper_agent.services.process import process_paper
from paper_agent.services.repro import generate_repro_plan
from paper_agent.services.search import ingest_papers, search_sources


def open_lib() -> Iterator[Library]:
    """每请求独立打开账本连接，请求结束关闭。"""
    lib = paths.library(load_config())
    try:
        yield lib
    finally:
        lib.close()


def retriever() -> Retriever:
    cfg = load_config()
    return Retriever(VectorStore(paths.vector_dir(cfg)), cfg=cfg)


def resolve_sid(sid: str, lib: Library) -> str:
    """id 片段解析（详情/删除/锚定共用）：唯一匹配返回全 id，歧义 400，无匹配 404。"""
    if lib.get(sid) is not None:
        return sid
    matches = lib.find(sid)
    if len(matches) == 1:
        return matches[0]
    if len(matches) > 1:
        raise HTTPException(400, f"「{sid}」匹配多条：{', '.join(matches)}")
    raise HTTPException(404, f"未找到论文：{sid}")


def paper_to_dict(p: Paper) -> dict:
    return {
        "source_id": p.source_id,
        "source": p.source,
        "title": p.title,
        "authors": p.authors,
        "year": p.year,
        "doi": p.doi,
        "citations": p.citations,
        "has_pdf": bool(p.pdf_urls),
        "pdf_urls": p.pdf_urls,
        "landing_page": p.landing_page,
        "abstract_only": p.abstract_only,
    }


def record_to_dict(rec: PaperRecord, *, with_abstract: bool = False) -> dict:
    out = paper_to_dict(rec.paper)
    out["abstract"] = rec.paper.abstract if with_abstract else ""
    manual, manual_reason = needs_manual_supplement(rec)
    out.update({"status": rec.status, "error": rec.error, "added_at": rec.added_at, "tag": rec.tag,
                "has_local_file": bool(rec.pdf_path and Path(rec.pdf_path).is_file()),
                "local_file_type": Path(rec.pdf_path).suffix.lower().lstrip(".") if rec.pdf_path else None,
                "needs_manual": manual, "manual_reason": manual_reason,
                "download_attempts": rec.download_attempts,
                "cooldown_seconds": int(cooldown_remaining(rec).total_seconds())})
    return out

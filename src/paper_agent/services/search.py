"""候选论文去重入库服务（供在线找论文与 Agent 发现卡片共用）。"""

from __future__ import annotations

from dataclasses import dataclass, field, replace

from paper_agent.library import Library, PaperRecord
from paper_agent.models import Paper


@dataclass
class IngestResult:
    new_papers: list[PaperRecord] = field(default_factory=list)
    duplicates: int = 0
    selected_ids: list[str] = field(default_factory=list)


def ingest_papers(
    papers: list[Paper],
    *,
    lib: Library,
    tag: str | None = None,
    commit: bool = True,
) -> IngestResult:
    """把选中的候选入库；按 DOI / 规范化标题自动与现有库去重合并。"""
    out = IngestResult()
    for p in papers:
        duplicate_id = lib.find_duplicate(p)
        if duplicate_id and duplicate_id != p.source_id:
            p = replace(p, source_id=duplicate_id)
        is_new = lib.upsert_paper(p, tag=tag, commit=commit)
        if p.source_id not in out.selected_ids:
            out.selected_ids.append(p.source_id)
        if is_new:
            rec = lib.get(p.source_id)
            if rec:
                out.new_papers.append(rec)
        else:
            out.duplicates += 1
    return out

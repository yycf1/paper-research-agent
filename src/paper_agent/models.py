"""数据模型：Paper 与标题归一化/跨源合并。"""

from __future__ import annotations

import re
from dataclasses import dataclass, field

# 生命周期主链路：discovered → downloaded → parsed → analyzed → indexed
STATUSES = ["discovered", "downloaded", "parsed", "analyzed", "indexed"]
# 失败标记（不在主链路上，可通过重试回到 discovered）
FAILED_STATUSES = ["download_failed"]

_PUNCT_RE = re.compile(r"[\W_]+", re.UNICODE)


@dataclass
class Paper:
    """一篇论文的跨源统一元数据。source_id 为全局唯一键（如 openalex:W2741809807）。"""

    source: str  # openalex / semanticscholar / crossref / dblp / arxiv / huggingface / europepmc / core
    source_id: str
    title: str
    authors: list[str] = field(default_factory=list)
    abstract: str = ""
    year: int | None = None
    doi: str | None = None
    citations: int | None = None
    # 候选 PDF 下载地址，按优先级排序；下载器逐个尝试并以 %PDF 魔数校验
    pdf_urls: list[str] = field(default_factory=list)
    landing_page: str | None = None
    abstract_only: bool = False  # True：无 OA 全文，仅摘要可入知识库
    venue: str = ""  # 期刊或会议名
    influential_citations: int | None = None  # 高影响力引用数（Semantic Scholar）
    recent_citations: int | None = None  # 近两年被引次数（OpenAlex counts_by_year）
    upvotes: int | None = None  # 社区热度点赞（HuggingFace Papers）


def normalize_title(title: str) -> str:
    """标题归一化（跨源去重用）：小写、去标点、压缩空白。"""
    return _PUNCT_RE.sub(" ", title.lower()).strip()


def _max_opt_int(a: int | None, b: int | None) -> int | None:
    if a is None:
        return b
    if b is None:
        return a
    return max(a, b)


def merge_papers(a: Paper, b: Paper) -> Paper:
    """合并两源的同篇论文：以 a 为底，用 b 补空缺字段，pdf_urls 取并集（保持顺序），引用/热度取较高值。"""
    urls = list(a.pdf_urls) + [u for u in b.pdf_urls if u not in a.pdf_urls]
    return Paper(
        source=a.source,
        source_id=a.source_id,
        title=a.title or b.title,
        authors=a.authors or b.authors,
        abstract=a.abstract if len(a.abstract) >= len(b.abstract) else b.abstract,
        year=a.year or b.year,
        doi=a.doi or b.doi,
        citations=_max_opt_int(a.citations, b.citations),
        pdf_urls=urls,
        landing_page=a.landing_page or b.landing_page,
        abstract_only=not urls,
        venue=a.venue or b.venue,
        influential_citations=_max_opt_int(a.influential_citations, b.influential_citations),
        recent_citations=_max_opt_int(a.recent_citations, b.recent_citations),
        upvotes=_max_opt_int(a.upvotes, b.upvotes),
    )

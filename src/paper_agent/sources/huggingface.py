"""HuggingFace Papers client：AI / ML 前沿社区热榜与混合检索（免 Key，带社区点赞热度与 arXiv PDF）。

API 端点：https://huggingface.co/api/papers/search?q=...&limit=...
"""

from __future__ import annotations

import re
import time

from paper_agent.models import Paper
from paper_agent.sources import SourceUnavailable
from paper_agent.sources._http import http_get

_API = "https://huggingface.co/api/papers/search"
_ARXIV_ID_RE = re.compile(r"^\d{4}\.\d{4,5}(?:v\d+)?$")
_WS_RE = re.compile(r"\s+")


def parse_item(item: dict) -> Paper:
    paper = item.get("paper") if isinstance(item.get("paper"), dict) else item
    pid = str(paper.get("id") or item.get("id") or "").strip()
    title = _WS_RE.sub(" ", str(paper.get("title") or item.get("title") or "")).strip()
    summary = _WS_RE.sub(" ", str(paper.get("summary") or item.get("summary") or "")).strip()

    authors: list[str] = []
    for a in paper.get("authors") or item.get("authors") or []:
        if isinstance(a, dict):
            name = str(a.get("name") or "").strip()
        else:
            name = str(a or "").strip()
        if name:
            authors.append(name)

    pub = str(paper.get("publishedAt") or item.get("publishedAt") or "").strip()
    year = int(pub[:4]) if len(pub) >= 4 and pub[:4].isdigit() else None

    upvotes_raw = paper.get("upvotes")
    if upvotes_raw is None:
        upvotes_raw = item.get("upvotes")
    upvotes = upvotes_raw if isinstance(upvotes_raw, int) else None

    pdf_urls = [f"https://arxiv.org/pdf/{pid}"] if _ARXIV_ID_RE.match(pid) else []
    landing = f"https://huggingface.co/papers/{pid}" if pid else None

    org = paper.get("organization") or item.get("organization")
    org_name = str(org.get("fullname") or org.get("name") or "").strip() if isinstance(org, dict) else ""
    venue = f"HuggingFace · {org_name}" if org_name else "HuggingFace Papers"

    return Paper(
        source="huggingface",
        source_id=f"huggingface:{pid}" if pid else "",
        title=title,
        authors=authors[:20],
        abstract=summary,
        year=year,
        doi=None,
        citations=None,
        pdf_urls=pdf_urls,
        landing_page=landing,
        abstract_only=not pdf_urls,
        venue=venue,
        upvotes=upvotes,
    )


def parse_response(data: object) -> list[Paper]:
    rows = data if isinstance(data, list) else (data.get("papers") or data.get("results") or [] if isinstance(data, dict) else [])
    return [p for p in (parse_item(x) for x in rows if isinstance(x, dict)) if p.title and p.source_id]


def search(
    query: str,
    max_results: int = 10,
    year_from: int | None = None,
    *,
    proxy: str = "",
    field: str = "all",
    author: str | None = None,
    sort: str = "relevance",
    year_to: int | None = None,
    oa_only: bool = False,
    offset: int = 0,
) -> list[Paper]:
    _ = (field, sort)
    if offset >= 100:
        return []
    q = query.strip()
    if author and author.strip():
        q = f"{q} {author.strip()}".strip()
    limit = min(100, max(1, offset + max_results))
    resp = http_get(
        _API,
        params={"q": q[:250], "limit": limit},
        proxy=proxy,
        timeout=(5, 14),
        retries=0,
    )
    if resp.status_code != 200:
        raise SourceUnavailable(f"HuggingFace Papers HTTP {resp.status_code}：{resp.text[:120]}")
    papers = parse_response(resp.json())
    if year_from:
        papers = [p for p in papers if p.year is None or p.year >= year_from]
    if year_to:
        papers = [p for p in papers if p.year is None or p.year <= year_to]
    if oa_only:
        papers = [p for p in papers if p.pdf_urls]
    return papers[offset : offset + max_results] if offset > 0 else papers[:max_results]


def probe(proxy: str = "") -> str:
    started = time.perf_counter()
    resp = http_get(_API, params={"q": "transformer", "limit": 1}, proxy=proxy, timeout=(5, 12), retries=0)
    cost = time.perf_counter() - started
    if resp.status_code != 200:
        raise SourceUnavailable(f"HuggingFace Papers HTTP {resp.status_code}")
    return f"HTTP 200，检索通道正常（{cost:.1f}s）"

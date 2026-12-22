"""Semantic Scholar Academic Graph client：2.1 亿+全学科论文，支持引用数、高影响力引用与 OA PDF。

API 文档：https://api.semanticscholar.org/api-docs/graph
- 免 Key 即可使用（公用额度易触发 429 限流）；可在设置页或 .env 配置免费 S2_API_KEY 提速；
- 返回 citationCount、influentialCitationCount、venue、openAccessPdf 与 externalIds（DOI/ArXiv）。
"""

from __future__ import annotations

import os
import time
from urllib.parse import urlsplit

from paper_agent.models import Paper
from paper_agent.sources import SourceUnavailable
from paper_agent.sources._http import http_get

_API = "https://api.semanticscholar.org/graph/v1/paper/search"
_FIELDS = (
    "paperId,title,authors,year,abstract,citationCount,influentialCitationCount,"
    "venue,externalIds,openAccessPdf,url"
)


def _resolve_api_key(api_key: str = "") -> str:
    return (
        (api_key or "").strip()
        or os.environ.get("S2_API_KEY", "").strip()
        or os.environ.get("SEMANTIC_SCHOLAR_API_KEY", "").strip()
    )


def _check_response(response, *, api_key: str = "") -> None:
    if response.status_code == 200:
        return
    status = response.status_code
    key = _resolve_api_key(api_key)
    if status == 429:
        hint = "临时请求限流，请稍后重试"
        if not key:
            hint += "（可在设置页填写免费 Semantic Scholar API Key 提升额度）"
        raise SourceUnavailable(f"Semantic Scholar HTTP 429：{hint}")
    if status in {401, 403}:
        raise SourceUnavailable("Semantic Scholar HTTP 403：API Key 无效或无权限，请检查设置")
    raise SourceUnavailable(f"Semantic Scholar HTTP {status}：{response.text[:120]}")


def parse_paper(item: dict) -> Paper:
    pid = str(item.get("paperId") or "").strip()
    title = str(item.get("title") or "").strip()
    authors = [
        str(a.get("name") or "").strip()
        for a in (item.get("authors") or [])
        if isinstance(a, dict) and str(a.get("name") or "").strip()
    ]
    ext = item.get("externalIds") or {}
    doi = str(ext.get("DOI") or "").strip() or None
    arxiv_id = str(ext.get("ArXiv") or "").strip()

    pdf_urls: list[str] = []
    oa_pdf = item.get("openAccessPdf")
    if isinstance(oa_pdf, dict):
        u = str(oa_pdf.get("url") or "").strip()
        if u and urlsplit(u).scheme in {"http", "https"}:
            pdf_urls.append(u)
    if arxiv_id:
        arxiv_pdf = f"https://arxiv.org/pdf/{arxiv_id}"
        if arxiv_pdf not in pdf_urls:
            pdf_urls.append(arxiv_pdf)

    year_val = item.get("year")
    year = year_val if isinstance(year_val, int) else None
    cites = item.get("citationCount")
    influential = item.get("influentialCitationCount")
    venue = str(item.get("venue") or "").strip()
    landing = str(item.get("url") or "").strip() or (f"https://doi.org/{doi}" if doi else None)

    return Paper(
        source="semanticscholar",
        source_id=f"semanticscholar:{pid}" if pid else "",
        title=title,
        authors=authors[:20],
        abstract=str(item.get("abstract") or "").strip(),
        year=year,
        doi=doi,
        citations=cites if isinstance(cites, int) else None,
        pdf_urls=pdf_urls,
        landing_page=landing,
        abstract_only=not pdf_urls,
        venue=venue,
        influential_citations=influential if isinstance(influential, int) else None,
    )


def parse_response(data: dict) -> list[Paper]:
    rows = data.get("data") or []
    return [p for p in (parse_paper(x) for x in rows if isinstance(x, dict)) if p.title and p.source_id]


def build_params(
    query: str,
    max_results: int,
    year_from: int | None = None,
    *,
    author: str | None = None,
    year_to: int | None = None,
    oa_only: bool = False,
    offset: int = 0,
) -> dict:
    q = query.strip()
    if author and author.strip():
        q = f"{q} {author.strip()}".strip()
    params: dict = {
        "query": q,
        "limit": max(1, min(100, int(max_results))),
        "offset": max(0, int(offset)),
        "fields": _FIELDS,
    }
    if year_from or year_to:
        lo = str(year_from) if year_from else ""
        hi = str(year_to) if year_to else ""
        params["year"] = f"{lo}-{hi}"
    if oa_only:
        params["openAccessPdf"] = ""
    return params


def search(
    query: str,
    max_results: int = 10,
    year_from: int | None = None,
    *,
    proxy: str = "",
    api_key: str = "",
    field: str = "all",
    author: str | None = None,
    sort: str = "relevance",
    year_to: int | None = None,
    oa_only: bool = False,
    offset: int = 0,
) -> list[Paper]:
    _ = (field, sort)  # S2 /paper/search 按相关度返回，排序由服务层统一处理
    key = _resolve_api_key(api_key)
    headers = {"x-api-key": key} if key else None
    params = build_params(
        query,
        max_results,
        year_from,
        author=author,
        year_to=year_to,
        oa_only=oa_only,
        offset=offset,
    )
    resp = http_get(_API, params=params, headers=headers, proxy=proxy, timeout=(6, 18), retries=0)
    _check_response(resp, api_key=key)
    papers = parse_response(resp.json())
    if oa_only:
        papers = [p for p in papers if p.pdf_urls]
    return papers


def probe(proxy: str = "", api_key: str = "") -> str:
    key = _resolve_api_key(api_key)
    headers = {"x-api-key": key} if key else None
    started = time.perf_counter()
    resp = http_get(
        _API,
        params={"query": "transformer", "limit": 1, "fields": "paperId,title"},
        headers=headers,
        proxy=proxy,
        timeout=(6, 15),
        retries=0,
    )
    cost = time.perf_counter() - started
    _check_response(resp, api_key=key)
    return f"HTTP 200，检索通道正常（{cost:.1f}s）"

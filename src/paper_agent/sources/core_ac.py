"""CORE API v3 client：全球最大的开放获取（OA）论文全文聚合库，适合补充免费 PDF。

API 文档：https://api.core.ac.uk/docs/v3
- 匿名访问额度较紧，建议在设置页或 .env 配置免费申请的 CORE_API_KEY。
"""

from __future__ import annotations

import os
import time
from urllib.parse import urlsplit

from paper_agent.models import Paper
from paper_agent.sources import SourceUnavailable
from paper_agent.sources._http import http_get

_API = "https://api.core.ac.uk/v3/search/works"


def _resolve_api_key(api_key: str = "") -> str:
    return (api_key or "").strip() or os.environ.get("CORE_API_KEY", "").strip()


def _check_response(response, *, api_key: str = "") -> None:
    if response.status_code == 200:
        return
    status = response.status_code
    key = _resolve_api_key(api_key)
    if status in {401, 403}:
        hint = "需要配置免费 CORE API Key（可在设置页填写）" if not key else "CORE API Key 无效或无权限"
        raise SourceUnavailable(f"CORE HTTP {status}：{hint}")
    if status == 429:
        hint = "临时请求限流" + ("（配置免费 CORE API Key 可大幅提升配额）" if not key else "")
        raise SourceUnavailable(f"CORE HTTP 429：{hint}")
    raise SourceUnavailable(f"CORE HTTP {status}：{response.text[:120]}")


def parse_work(item: dict) -> Paper:
    wid = str(item.get("id") or "").strip()
    title = str(item.get("title") or "").strip()

    authors: list[str] = []
    for a in item.get("authors") or []:
        if isinstance(a, dict):
            name = str(a.get("name") or "").strip()
        else:
            name = str(a or "").strip()
        if name:
            authors.append(name)

    year_raw = item.get("yearPublished")
    year = year_raw if isinstance(year_raw, int) else None
    doi = str(item.get("doi") or "").replace("https://doi.org/", "").strip() or None
    cites = item.get("citationCount")

    pdf_urls: list[str] = []
    candidates = [item.get("downloadUrl"), *(item.get("sourceFulltextUrls") or [])]
    for u in candidates:
        s = str(u or "").strip()
        if s and urlsplit(s).scheme in {"http", "https"} and s not in pdf_urls:
            pdf_urls.append(s)

    landing: str | None = None
    for lk in item.get("links") or []:
        if isinstance(lk, dict) and lk.get("type") in ("display", "reader"):
            u = str(lk.get("url") or "").strip()
            if u and urlsplit(u).scheme in {"http", "https"}:
                landing = u
                break
    if landing is None:
        landing = f"https://doi.org/{doi}" if doi else (f"https://core.ac.uk/works/{wid}" if wid else None)

    journals = item.get("journals") or []
    venue = ""
    if isinstance(journals, list) and journals and isinstance(journals[0], dict):
        venue = str(journals[0].get("title") or "").strip()
    if not venue:
        venue = str(item.get("publisher") or "").strip()

    return Paper(
        source="core",
        source_id=f"core:{wid}" if wid else "",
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
    )


def parse_response(data: dict) -> list[Paper]:
    rows = data.get("results") or []
    return [p for p in (parse_work(x) for x in rows if isinstance(x, dict)) if p.title and p.source_id]


def build_query(
    query: str,
    year_from: int | None = None,
    *,
    field: str = "all",
    author: str | None = None,
    year_to: int | None = None,
) -> str:
    clean = query.replace('"', " ").strip()
    clauses: list[str] = []
    if field == "title":
        clauses.append(f'title:("{clean}")')
    elif field == "abstract":
        clauses.append(f'abstract:("{clean}")')
    else:
        clauses.append(f"({clean})")
    if author and author.strip():
        clauses.append(f'authors:("{author.strip()}")')
    if year_from:
        clauses.append(f"yearPublished>={year_from}")
    if year_to:
        clauses.append(f"yearPublished<={year_to}")
    return " AND ".join(clauses)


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
    _ = sort
    key = _resolve_api_key(api_key)
    headers = {"Authorization": f"Bearer {key}"} if key else None
    params: dict = {
        "q": build_query(query, year_from, field=field, author=author, year_to=year_to),
        "limit": max(1, min(100, int(max_results))),
        "offset": max(0, int(offset)),
    }
    resp = http_get(_API, params=params, headers=headers, proxy=proxy, timeout=(6, 18), retries=0)
    _check_response(resp, api_key=key)
    papers = parse_response(resp.json())
    if oa_only:
        papers = [p for p in papers if p.pdf_urls]
    return papers


def probe(proxy: str = "", api_key: str = "") -> str:
    key = _resolve_api_key(api_key)
    headers = {"Authorization": f"Bearer {key}"} if key else None
    started = time.perf_counter()
    resp = http_get(
        _API,
        params={"q": "transformer", "limit": 1},
        headers=headers,
        proxy=proxy,
        timeout=(6, 15),
        retries=0,
    )
    cost = time.perf_counter() - started
    _check_response(resp, api_key=key)
    return f"HTTP 200，检索通道正常（{cost:.1f}s）"

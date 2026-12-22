"""Crossref REST client：1.5 亿+全学科权威 DOI 题录（含大量中英文期刊与顶会，免 Key）。

API 文档：https://api.crossref.org/swagger-ui/index.html
- 支持中英文关键词检索、按引用数（is-referenced-by-count）和出版时间排序；
- 携带 mailto 可进入 Polite Pool 提升响应速度。
"""

from __future__ import annotations

import html
import re
import time
from urllib.parse import urlsplit

from paper_agent.models import Paper
from paper_agent.sources import SourceUnavailable
from paper_agent.sources._http import http_get

_API = "https://api.crossref.org/works"
_SELECT = (
    "DOI,title,author,abstract,issued,published,published-online,published-print,"
    "created,is-referenced-by-count,container-title,URL,link"
)
_TAG_RE = re.compile(r"<[^>]+>")
_WS_RE = re.compile(r"\s+")


def _extract_year(item: dict) -> int | None:
    for key in ("issued", "published", "published-online", "published-print", "created"):
        sec = item.get(key)
        if not isinstance(sec, dict):
            continue
        parts = sec.get("date-parts")
        if isinstance(parts, list) and parts and isinstance(parts[0], list) and parts[0]:
            yr = parts[0][0]
            if isinstance(yr, int) and 1900 <= yr <= 2100:
                return yr
    return None


def _clean_abstract(raw: str) -> str:
    if not raw:
        return ""
    text = html.unescape(_TAG_RE.sub(" ", raw))
    text = _WS_RE.sub(" ", text).strip()
    if text.lower().startswith("abstract "):
        text = text[9:].strip()
    return text


def parse_item(item: dict) -> Paper:
    doi = str(item.get("DOI") or "").strip()
    titles = item.get("title") or []
    title = _WS_RE.sub(" ", html.unescape(str(titles[0] if isinstance(titles, list) and titles else titles or ""))).strip()

    authors: list[str] = []
    for a in item.get("author") or []:
        if not isinstance(a, dict):
            continue
        name = str(a.get("name") or "").strip()
        if not name:
            given = str(a.get("given") or "").strip()
            family = str(a.get("family") or "").strip()
            name = f"{given} {family}".strip()
        if name:
            authors.append(name)

    containers = item.get("container-title") or []
    venue = str(containers[0] if isinstance(containers, list) and containers else containers or "").strip()
    venue = html.unescape(venue)

    pdf_urls: list[str] = []
    for lk in item.get("link") or []:
        if not isinstance(lk, dict):
            continue
        ctype = str(lk.get("content-type") or "").lower()
        u = str(lk.get("URL") or "").strip()
        if u and urlsplit(u).scheme in {"http", "https"} and "pdf" in ctype and u not in pdf_urls:
            pdf_urls.append(u)

    cites = item.get("is-referenced-by-count")
    landing = str(item.get("URL") or "").strip() or (f"https://doi.org/{doi}" if doi else None)
    sid = f"crossref:{doi}" if doi else ""

    return Paper(
        source="crossref",
        source_id=sid,
        title=title,
        authors=authors[:20],
        abstract=_clean_abstract(str(item.get("abstract") or "")),
        year=_extract_year(item),
        doi=doi or None,
        citations=cites if isinstance(cites, int) else None,
        pdf_urls=pdf_urls,
        landing_page=landing,
        abstract_only=not pdf_urls,
        venue=venue,
    )


def parse_response(data: dict) -> list[Paper]:
    items = ((data.get("message") or {}).get("items")) or []
    return [p for p in (parse_item(x) for x in items if isinstance(x, dict)) if p.title and p.source_id]


def build_params(
    query: str,
    max_results: int,
    year_from: int | None = None,
    *,
    field: str = "all",
    author: str | None = None,
    sort: str = "relevance",
    year_to: int | None = None,
    offset: int = 0,
    email: str = "",
) -> dict:
    rows = max(1, min(100, int(max_results)))
    params: dict = {
        "rows": rows,
        "offset": max(0, int(offset)),
        "select": _SELECT,
    }
    q = query.strip()
    if field == "title":
        params["query.title"] = q
    else:
        params["query"] = q
    if author and author.strip():
        params["query.author"] = author.strip()
    filters: list[str] = []
    if year_from:
        filters.append(f"from-pub-date:{year_from}")
    if year_to:
        filters.append(f"until-pub-date:{year_to}")
    if filters:
        params["filter"] = ",".join(filters)
    if sort in ("citations", "hot"):
        params["sort"] = "is-referenced-by-count"
        params["order"] = "desc"
    elif sort == "newest":
        params["sort"] = "published"
        params["order"] = "desc"
    if email:
        params["mailto"] = email
    return params


def search(
    query: str,
    max_results: int = 10,
    year_from: int | None = None,
    *,
    proxy: str = "",
    email: str = "",
    field: str = "all",
    author: str | None = None,
    sort: str = "relevance",
    year_to: int | None = None,
    oa_only: bool = False,
    offset: int = 0,
) -> list[Paper]:
    params = build_params(
        query,
        max_results,
        year_from,
        field=field,
        author=author,
        sort=sort,
        year_to=year_to,
        offset=offset,
        email=email,
    )
    resp = http_get(_API, params=params, proxy=proxy, timeout=(8, 22))
    if resp.status_code != 200:
        raise SourceUnavailable(f"Crossref HTTP {resp.status_code}：{resp.text[:120]}")
    papers = parse_response(resp.json())
    if oa_only:
        papers = [p for p in papers if p.pdf_urls]
    return papers


def probe(proxy: str = "", email: str = "") -> str:
    params: dict = {"query": "transformer", "rows": 1, "select": "DOI,title"}
    if email:
        params["mailto"] = email
    started = time.perf_counter()
    resp = http_get(_API, params=params, proxy=proxy, timeout=(8, 15))
    cost = time.perf_counter() - started
    if resp.status_code != 200:
        raise SourceUnavailable(f"Crossref HTTP {resp.status_code}")
    return f"HTTP 200，检索通道正常（{cost:.1f}s）"

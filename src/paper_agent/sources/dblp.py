"""DBLP client：计算机与 AI 顶会顶刊权威开放题录（免 Key、极速、结构清晰）。

API 文档：https://dblp.org/faq/How+to+use+the+dblp+search+API.html
- 适合 CS / AI / 系统 / 数据库 / NLP / CV 论文检索；
- 无引用数与摘要，但在跨源 DOI/标题合并时可精准补全顶会/顶刊名与官方链接。
"""

from __future__ import annotations

import html
import re
import time
from urllib.parse import urlsplit

from paper_agent.models import Paper
from paper_agent.sources import SourceUnavailable
from paper_agent.sources._http import http_get

_API = "https://dblp.org/search/publ/api"
_ARXIV_RE = re.compile(r"arxiv\.org/(?:abs|pdf)/([0-9]{4}\.[0-9]{4,5}(?:v\d+)?|[a-z-]+/\d{7})", re.I)
_TAG_RE = re.compile(r"<[^>]+>")
_WS_RE = re.compile(r"\s+")


def _extract_authors(raw: object) -> list[str]:
    if not isinstance(raw, dict):
        return []
    auth = raw.get("author")
    items = auth if isinstance(auth, list) else ([auth] if auth else [])
    out: list[str] = []
    for it in items:
        if isinstance(it, dict):
            name = str(it.get("text") or "").strip()
        else:
            name = str(it or "").strip()
        # DBLP 同名作者常带 4 位消歧编号（如 "Wei Li 0001"）
        name = re.sub(r"\s+\d{4}$", "", name).strip()
        if name:
            out.append(name)
    return out[:20]


def _extract_links(info: dict) -> tuple[list[str], str | None]:
    ee = info.get("ee")
    urls = ee if isinstance(ee, list) else ([ee] if isinstance(ee, str) and ee else [])
    pdf_urls: list[str] = []
    landing: str | None = None
    for raw_u in urls:
        u = str(raw_u or "").strip()
        if not u or urlsplit(u).scheme not in {"http", "https"}:
            continue
        if landing is None:
            landing = u
        m = _ARXIV_RE.search(u)
        if m:
            pdf = f"https://arxiv.org/pdf/{m.group(1)}"
            if pdf not in pdf_urls:
                pdf_urls.append(pdf)
        elif u.lower().endswith(".pdf") and u not in pdf_urls:
            pdf_urls.append(u)
    if landing is None:
        fallback = str(info.get("url") or "").strip()
        if fallback and urlsplit(fallback).scheme in {"http", "https"}:
            landing = fallback
    return pdf_urls, landing


def parse_hit(hit: dict) -> Paper:
    info = hit.get("info") if isinstance(hit.get("info"), dict) else {}
    key = str(info.get("key") or hit.get("@id") or "").strip()
    raw_title = html.unescape(_TAG_RE.sub("", str(info.get("title") or "")))
    title = _WS_RE.sub(" ", raw_title).strip().rstrip(".")
    year_s = str(info.get("year") or "").strip()
    year = int(year_s) if year_s.isdigit() else None
    raw_venue = info.get("venue")
    if isinstance(raw_venue, list):
        venue = " / ".join(str(v).strip() for v in raw_venue if str(v).strip())
    else:
        venue = str(raw_venue or "").strip()
    doi = str(info.get("doi") or "").strip() or None
    pdf_urls, landing = _extract_links(info)
    if landing is None and doi:
        landing = f"https://doi.org/{doi}"

    return Paper(
        source="dblp",
        source_id=f"dblp:{key}" if key else "",
        title=title,
        authors=_extract_authors(info.get("authors")),
        abstract="",
        year=year,
        doi=doi,
        citations=None,
        pdf_urls=pdf_urls,
        landing_page=landing,
        abstract_only=not pdf_urls,
        venue=venue,
    )


def parse_response(data: dict) -> list[Paper]:
    hits = (((data.get("result") or {}).get("hits") or {}).get("hit")) or []
    if isinstance(hits, dict):
        hits = [hits]
    return [p for p in (parse_hit(h) for h in hits if isinstance(h, dict)) if p.title and p.source_id]


def build_params(
    query: str,
    max_results: int,
    *,
    author: str | None = None,
    year_from: int | None = None,
    year_to: int | None = None,
    offset: int = 0,
) -> dict:
    q = query.strip()
    if author and author.strip():
        q = f"{q} author:{author.strip()}".strip()
    if year_from and year_to and year_from == year_to:
        q = f"{q} year:{year_from}".strip()
    return {
        "q": q,
        "format": "json",
        "h": max(1, min(100, int(max_results))),
        "f": max(0, int(offset)),
    }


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
    # 存在年份区间过滤时适当多拉一点再过滤，减少丢条数
    fetch_h = min(100, max_results * 2) if (year_from or year_to) and max_results <= 50 else max_results
    params = build_params(
        query,
        fetch_h,
        author=author,
        year_from=year_from,
        year_to=year_to,
        offset=offset,
    )
    resp = http_get(_API, params=params, proxy=proxy, timeout=(6, 15))
    if resp.status_code != 200:
        body = (resp.text or "").lstrip()
        if resp.status_code in {202, 403, 429} or body.lower().startswith(("<!doctype", "<html")):
            raise SourceUnavailable(
                f"DBLP 触发访问限制（HTTP {resp.status_code}），请稍后重试或通过上方「学术网站」访问"
            )
        raise SourceUnavailable(f"DBLP HTTP {resp.status_code}：{body[:120]}")
    try:
        payload = resp.json()
    except ValueError as exc:
        raise SourceUnavailable("DBLP 返回非 JSON 响应（可能触发站点校验），已自动跳过") from exc
    papers = parse_response(payload)
    if year_from:
        papers = [p for p in papers if p.year is None or p.year >= year_from]
    if year_to:
        papers = [p for p in papers if p.year is None or p.year <= year_to]
    if oa_only:
        papers = [p for p in papers if p.pdf_urls]
    return papers[:max_results]


def probe(proxy: str = "") -> str:
    started = time.perf_counter()
    resp = http_get(_API, params={"q": "transformer", "format": "json", "h": 1}, proxy=proxy, timeout=(6, 12))
    cost = time.perf_counter() - started
    if resp.status_code != 200:
        raise SourceUnavailable(f"DBLP HTTP {resp.status_code}")
    return f"HTTP 200，检索通道正常（{cost:.1f}s）"

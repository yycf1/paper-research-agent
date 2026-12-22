"""OpenAlex client：支持 OPENALEX_API_KEY，匿名预算与账号额度分别诊断。

API 文档：https://docs.openalex.org
- search 支持自然语言关键词；摘要以倒排索引返回，需重建；
- PDF 候选优先使用直接地址，收集 locations 中开放副本，再尝试 OA 落地页。
"""

from __future__ import annotations

from datetime import UTC, datetime
import re
import os
import time
from urllib.parse import quote, urlsplit

from paper_agent.models import Paper
from paper_agent.sources import SourceUnavailable
from paper_agent.sources._http import http_get

_API = "https://api.openalex.org/works"

_SELECT = (
    "id,doi,display_name,authorships,publication_year,cited_by_count,counts_by_year,"
    "abstract_inverted_index,open_access,best_oa_location,primary_location,locations"
)


def _resolve_api_key(api_key: str = "") -> str:
    return (api_key or "").strip() or os.environ.get("OPENALEX_API_KEY", "").strip()


def _authenticate(params: dict, api_key: str = "") -> dict:
    key = _resolve_api_key(api_key)
    return {**params, **({"api_key": key} if key else {})}


def _check_response(response, *, api_key: str = "") -> None:
    if response.status_code == 200:
        return
    status = response.status_code
    key = _resolve_api_key(api_key)
    text = response.text[:500]
    if key:
        text = text.replace(key, "[redacted]")
    remaining = response.headers.get("X-RateLimit-Remaining", "")
    if status == 429:
        exhausted = remaining == "0" or any(word in text.lower() for word in ("budget", "daily", "quota", "credit"))
        hint = "每日预算已耗尽，等待重置或调整账号额度" if exhausted else "临时请求限流，请稍后重试"
        if not key:
            hint += "；可在设置或 .env 配置免费 OPENALEX_API_KEY 提速"
    elif status in {401, 403}:
        hint = "认证或权限异常，请检查 OPENALEX_API_KEY"
    else:
        hint = "来源服务异常，可稍后重试"
    if status == 400:
        hint = f"检索条件或接口参数不被接受，请调整条件。{text[:120]}"
    raise SourceUnavailable(f"OpenAlex HTTP {status}：{hint}")


def rebuild_abstract(inverted: dict[str, list[int]]) -> str:
    """OpenAlex 摘要是「词 → 位置列表」的倒排索引，按位置重建原文。"""
    if not inverted:
        return ""
    positions = [(i, word) for word, idxs in inverted.items() for i in idxs]
    positions.sort()
    return " ".join(word for _, word in positions)


def _recent_citations_from_counts(counts_by_year: object) -> int | None:
    if not isinstance(counts_by_year, list) or not counts_by_year:
        return None
    cur_year = datetime.now(UTC).year
    total = 0
    seen = False
    for entry in counts_by_year:
        if not isinstance(entry, dict):
            continue
        yr = entry.get("year")
        cnt = entry.get("cited_by_count")
        if isinstance(yr, int) and isinstance(cnt, int) and yr >= cur_year - 2:
            total += cnt
            seen = True
    return total if seen else 0


def parse_work(work: dict) -> Paper:
    oa = work.get("open_access") or {}
    best = work.get("best_oa_location") or {}
    primary = work.get("primary_location") or {}
    locations = [loc for loc in (work.get("locations") or []) if loc.get("is_oa") is True]
    pdf_urls: list[str] = []
    candidates = [best.get("pdf_url"), *(loc.get("pdf_url") for loc in locations),
                  primary.get("pdf_url"), oa.get("oa_url"), best.get("landing_page_url"),
                  *(loc.get("landing_page_url") for loc in locations)]
    for url in candidates:
        if isinstance(url, str) and urlsplit(url).scheme in {"http", "https"} and url not in pdf_urls:
            pdf_urls.append(url)
    authors = [
        a.get("author", {}).get("display_name", "") for a in (work.get("authorships") or [])
    ]
    raw_id = (work.get("id") or "").rsplit("/", 1)[-1]
    primary_source = primary.get("source") or best.get("source") or {}
    venue = str(primary_source.get("display_name") or "").strip() if isinstance(primary_source, dict) else ""
    return Paper(
        source="openalex",
        source_id=f"openalex:{raw_id}",
        title=(work.get("display_name") or "").strip(),
        authors=[a for a in authors if a],
        abstract=rebuild_abstract(work.get("abstract_inverted_index") or {}),
        year=work.get("publication_year"),
        doi=(work.get("doi") or "").replace("https://doi.org/", "") or None,
        citations=work.get("cited_by_count"),
        pdf_urls=pdf_urls,
        abstract_only=not pdf_urls,
        landing_page=best.get("landing_page_url") or primary.get("landing_page_url") or None,
        venue=venue,
        recent_citations=_recent_citations_from_counts(work.get("counts_by_year")),
    )


def parse_response(data: dict) -> list[Paper]:
    return [p for p in (parse_work(w) for w in data.get("results", [])) if p.title]


def refresh_pdf_urls(
    source_id: str,
    *,
    proxy: str = "",
    doi: str | None = None,
    api_key: str = "",
) -> list[str]:
    """按 Work ID 或已知 DOI 查询同篇开放副本；最多一次元数据请求。"""
    match = re.fullmatch(r"openalex:(W\d+)", source_id)
    if match:
        identifier = match[1]
    elif doi and re.fullmatch(r"10\.\d{4,9}/\S+", doi):
        identifier = "https://doi.org/" + quote(doi, safe="/")
    else:
        return []
    response = http_get(
        f"{_API}/{identifier}",
        params=_authenticate(
            {"select": "id,display_name,open_access,best_oa_location,primary_location,locations"},
            api_key=api_key,
        ),
        proxy=proxy,
        timeout=(6, 15),
        retries=0,
    )
    _check_response(response, api_key=api_key)
    return parse_work(response.json()).pdf_urls


def build_params(
    query: str,
    max_results: int,
    year_from: int | None = None,
    *,
    field: str = "all",
    author: str | None = None,
    sort: str = "relevance",
    year_to: int | None = None,
    oa_only: bool = False,
    offset: int = 0,
    email: str = "",
) -> dict:
    """构造 works 检索参数（纯函数，离线可测）。

    字段限定（M13）：all → search 参数（天然按相关度排序）；title/abstract →
    filter 的 title.search/abstract.search——此时 relevance_score 不可用，
    「相关度」排序退化为按引用数（确定性且通常更接近用户预期）。
    """
    def _clean(text: str) -> str:
        # filter 值里逗号分隔多个过滤、冒号分隔键值，自由文本中的它们必须清掉
        return " ".join(text.replace(",", " ").replace(":", " ").split())

    per_page = max(1, min(100, int(max_results)))
    params: dict = {"per-page": per_page, "select": _SELECT}
    if offset > 0:
        params["page"] = (offset // per_page) + 1
    filters: list[str] = []
    if field == "all":
        params["search"] = query
    elif field == "title":
        filters.append(f"title.search:{_clean(query)}")
    elif field == "abstract":
        filters.append(f"abstract.search:{_clean(query)}")
    if author:
        filters.append(f"raw_author_name.search:{_clean(author)}")
    if year_from:
        filters.append(f"from_publication_date:{year_from}-01-01")
    if year_to:
        filters.append(f"to_publication_date:{year_to}-12-31")
    if oa_only:
        filters.append("open_access.is_oa:true")
    if filters:
        params["filter"] = ",".join(filters)
    if sort in ("citations", "hot"):
        params["sort"] = "cited_by_count:desc"
    elif sort == "newest":
        params["sort"] = "publication_date:desc"
    elif field != "all":  # 字段限定下无相关度分值，退化为引用数排序
        params["sort"] = "cited_by_count:desc"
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
    api_key: str = "",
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
        oa_only=oa_only,
        offset=offset,
        email=email,
    )
    started = time.perf_counter()
    resp = http_get(_API, params=_authenticate(params, api_key=api_key), proxy=proxy, timeout=(8, 22))
    _check_response(resp, api_key=api_key)
    data = resp.json()
    papers = parse_response(data)
    _ = started  # 计时仅用于调试，probe 里另有计时
    return papers


def probe(proxy: str = "", email: str = "", api_key: str = "") -> str:
    """连通性探测（pa doctor 用）。成功返回描述，失败抛 SourceUnavailable。"""
    params = {"search": "electron", "per-page": 1, "select": "id"}
    if email:
        params["mailto"] = email
    started = time.perf_counter()
    resp = http_get(_API, params=_authenticate(params, api_key=api_key), proxy=proxy, timeout=(8, 18))
    cost = time.perf_counter() - started
    _check_response(resp, api_key=api_key)
    return f"HTTP 200，检索通道正常（{cost:.1f}s）"

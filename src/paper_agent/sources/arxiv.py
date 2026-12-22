"""arXiv client：搜索与 PDF 直下。

注意：
- 本机实测 export.arxiv.org 存在连接级屏蔽，需在 config.yaml 配 proxy 才可用；
  无代理时 http_get 抛 SourceUnavailable，上层降级跳过；
- 官方限速 1 请求/3 秒，模块内写死节流，不依赖调用方自觉。

时限说明（实测于腾讯云北京，2026-10）：
- arXiv 经 Fastly CDN 分发。短时间内的突发并发连接会被静默丢包——TCP SYN 或
  TLS 握手收不到回应，表现为「connect 超时」，而不是返回 429；
- 因此 connect 超时必须设短（5s）：失败是瞬时的，干等 10s 纯属浪费，快速失败
  后重试反而更容易成功（实测 10 次里前 3 次卡 25s，后 7 次 0.7~2.2s 成功）；
- 多个检索词必须合并成一次 OR 查询。3 个词各发一次 = 3 次触发丢包的机会，
  而且节流会让它们排成 9 秒以上的队。
"""

from __future__ import annotations

import re
import threading
import time
import xml.etree.ElementTree as ET

from paper_agent.models import Paper
from paper_agent.sources import SourceUnavailable
from paper_agent.sources._http import http_get

_API = "https://export.arxiv.org/api/query"
_MIN_INTERVAL = 3.0  # 官方限速：1 req/3s
# connect 超时 3s：实测正常握手 0.7~3s，失败则整段卡在 connect。
# 失败呈「连续几次全挂、然后全部恢复」的批次模式（Fastly 对出口 IP 的周期性丢包），
# 所以短超时 + 多次快速重试比长超时等一次更有效：3 次尝试最坏 3+0.5+3+0.5+3 = 10s，
# 正好落在检索预算内，成功率从约 40% 提到约 80%。
_TIMEOUT = (3, 12)
_RETRIES = 2
_RETRY_BACKOFF = 0.5

# 连续失败后的冷却（熔断）。链路进入丢包期后，继续重试只是把 10 秒的等待
# 重复给用户；冷却期内直接跳过，让多源检索靠其它源正常出结果。
_COOLDOWN_SECONDS = 60.0
_FAILURES_TO_TRIP = 2  # 连续失败达到这个次数才熔断，偶发一次不至于停用

_NS = {"a": "http://www.w3.org/2005/Atom"}
_WS_RE = re.compile(r"\s+")
_VERSION_RE = re.compile(r"v\d+$")

_last_request = 0.0
_throttle_lock = threading.Lock()  # 原来无锁：并发预取时多个线程同时通过判断，节流失效
_state_lock = threading.Lock()
_consecutive_failures = 0
_cooldown_until = 0.0


def _cooldown_remaining() -> float:
    with _state_lock:
        return max(0.0, _cooldown_until - time.monotonic())


def _note_result(ok: bool) -> None:
    global _consecutive_failures, _cooldown_until
    with _state_lock:
        if ok:
            _consecutive_failures = 0
            return
        _consecutive_failures += 1
        if _consecutive_failures >= _FAILURES_TO_TRIP:
            _cooldown_until = time.monotonic() + _COOLDOWN_SECONDS




def _throttle() -> None:
    """全局限速 1 req/3s。

    锁必须覆盖「读时间戳 → 等待 → 写时间戳」整段：原来只读写全局变量不加锁，
    并发预取时多个线程同时读到旧时间戳、同时判定无需等待，于是同一瞬间打出
    多个请求，正好触发 arXiv 的突发丢包。
    """
    global _last_request
    with _throttle_lock:
        wait = _MIN_INTERVAL - (time.monotonic() - _last_request)
        if wait > 0:
            time.sleep(wait)
        _last_request = time.monotonic()


def parse_atom(text: str) -> list[Paper]:
    """解析 Atom XML 为 Paper 列表（纯函数，离线可测）。"""
    root = ET.fromstring(text)
    papers: list[Paper] = []
    for entry in root.findall("a:entry", _NS):
        abs_url = (entry.findtext("a:id", default="", namespaces=_NS) or "").strip()
        rid = abs_url.rsplit("/", 1)[-1]
        bare = _VERSION_RE.sub("", rid)
        if not bare:
            continue
        title = _WS_RE.sub(" ", entry.findtext("a:title", default="", namespaces=_NS) or "").strip()
        summary = _WS_RE.sub(" ", entry.findtext("a:summary", default="", namespaces=_NS) or "").strip()
        authors = [
            (a.findtext("a:name", default="", namespaces=_NS) or "").strip()
            for a in entry.findall("a:author", _NS)
        ]
        published = (entry.findtext("a:published", default="", namespaces=_NS) or "").strip()
        year = int(published[:4]) if published[:4].isdigit() else None
        pdf_link = next(
            (
                link.get("href")
                for link in entry.findall("a:link", _NS)
                if link.get("type") == "application/pdf"
            ),
            None,
        )
        pdf_urls = [pdf_link] if pdf_link else [f"https://arxiv.org/pdf/{bare}"]
        cat = entry.find("a:category", _NS)
        cat_term = (cat.get("term") or "").strip() if cat is not None else ""
        venue = f"arXiv · {cat_term}" if cat_term else "arXiv"
        papers.append(
            Paper(
                source="arxiv",
                source_id=f"arxiv:{bare}",
                title=title,
                authors=[a for a in authors if a],
                abstract=summary,
                year=year,
                pdf_urls=pdf_urls,
                landing_page=abs_url or None,
                venue=venue,
            )
        )
    return papers


def build_search_query(
    query: str | list[str],
    year_from: int | None = None,
    *,
    field: str = "all",
    author: str | None = None,
    year_to: int | None = None,
) -> str:
    """构造 arXiv 检索式（纯函数，离线可测）。字段限定映射官方前缀 ti:/abs:/au:。

    query 可以是多个检索词：会合并成一次 OR 查询，见模块顶部时限说明。
    """
    prefix = {"all": "all", "title": "ti", "abstract": "abs"}.get(field, "all")
    terms = [query] if isinstance(query, str) else list(query)
    terms = [re.sub(r'["()\\]', " ", t).strip() for t in terms]
    terms = [t for t in terms if t]
    if not terms:
        raise ValueError("检索词为空")
    parts = [f'{prefix}:"{t}"' if " " in t else f"{prefix}:{t}" for t in terms]
    q = parts[0] if len(parts) == 1 else "(" + " OR ".join(parts) + ")"
    if author:
        author = re.sub(r"""["()\\]""", " ", author).strip()
        q += f' AND au:"{author}"'
    if year_from or year_to:
        lo = year_from or 1900
        hi = year_to or 2099
        q += f" AND submittedDate:[{lo}01010000 TO {hi}12312359]"
    return q


def search(
    query: str | list[str],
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
    """检索 arXiv。query 传列表时会合并成一次 OR 请求。

    合并请求时命中数上限按词数放大，否则多词的结果会互相挤占配额。
    """
    search_query = build_search_query(
        query, year_from, field=field, author=author, year_to=year_to
    )
    # arXiv 无引用数据：citations 排序退化为相关度；oa_only 无索引字段，由服务层后过滤兜底
    sort_by = "submittedDate" if sort == "newest" else "relevance"
    want = max_results * len(query) if isinstance(query, list) else max_results
    params = {
        "search_query": search_query,
        "start": max(0, int(offset)),
        "max_results": min(100, max(1, want)),
        "sortBy": sort_by,
    }
    remain = _cooldown_remaining()
    if remain > 0:
        raise SourceUnavailable(
            f"arXiv 连续连接失败，冷却中（剩余 {remain:.0f}s），本轮跳过"
        )
    _throttle()
    try:
        resp = http_get(
            _API,
            params=params,
            proxy=proxy,
            timeout=_TIMEOUT,
            retries=_RETRIES,
            backoff=_RETRY_BACKOFF,
        )
    except SourceUnavailable:
        _note_result(False)
        raise
    if resp.status_code != 200:
        _note_result(False)
        raise SourceUnavailable(f"arXiv HTTP {resp.status_code}")
    _note_result(True)
    return parse_atom(resp.text)


def probe(proxy: str = "") -> str:
    _throttle()
    started = time.perf_counter()
    resp = http_get(
        _API,
        params={"search_query": "all:electron", "max_results": 1},
        proxy=proxy,
        timeout=_TIMEOUT,
        retries=_RETRIES,
        backoff=_RETRY_BACKOFF,
    )
    cost = time.perf_counter() - started
    if resp.status_code != 200:
        raise SourceUnavailable(f"HTTP {resp.status_code}")
    return f"HTTP 200（{cost:.1f}s）"

"""数据源共享 HTTP helper：统一 UA、代理、超时、自动重试；网络异常统一包装为 SourceUnavailable。

本机网络对国际站点时好时坏（实测 OpenAlex 偶发读超时），因此这里对
连接类失败自动重试一次；限流（429）是正常响应，不受影响。
"""

from __future__ import annotations

import time

import requests

from paper_agent.sources import SourceUnavailable

UA = "paper-agent/0.1 (personal research reading tool)"


def http_get(
    url: str,
    *,
    params: dict | None = None,
    headers: dict[str, str] | None = None,
    proxy: str = "",
    timeout: tuple[float, float] = (8, 25),
    retries: int = 1,
    backoff: float = 1.5,
) -> requests.Response:
    """GET 并自动重试。backoff 为每次重试前的等待秒数。

    跨洋链路上的失败多是「连接/握手被丢包」而非服务端返回错误，这类失败
    重试往往立刻成功，因此 connect 超时应当设短（快速失败）而不是设长（干等）。
    """
    proxies = {"http": proxy, "https": proxy} if proxy else None
    req_headers = {"User-Agent": UA, **(headers or {})}
    last_exc: requests.RequestException | None = None
    for attempt in range(retries + 1):
        try:
            return requests.get(
                url,
                params=params,
                timeout=timeout,
                proxies=proxies,
                headers=req_headers,
            )
        except requests.RequestException as exc:
            last_exc = exc
            if attempt < retries:
                time.sleep(backoff)
    # requests exceptions can contain query credentials; retain the error type only.
    err_name = type(last_exc).__name__
    hint = "（如在受限网络下，可在设置中配置本地代理）" if "Timeout" in err_name or "Connection" in err_name else ""
    raise SourceUnavailable(f"网络请求失败（{err_name}）{hint}") from last_exc

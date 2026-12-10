"""数据源 client（OpenAlex / Europe PMC / arXiv）。

约定：
- 每个源模块提供 `search(query, max_results, year_from, proxy) -> list[Paper]` 与 `probe(proxy) -> str`；
- 源不可达（网络屏蔽/限流/HTTP 非 200）统一抛 `SourceUnavailable`，由上层捕获降级，不中断其他源；
- 解析逻辑抽成纯函数（parse_*），便于离线单测。
"""

from __future__ import annotations


class SourceUnavailable(Exception):
    """数据源不可达（网络屏蔽/限流/服务异常）。上层捕获后降级提示。"""


# 子模块反向导入本包的 SourceUnavailable，必须先定义再导入子模块
from paper_agent.sources import arxiv as _arxiv  # noqa: E402
from paper_agent.sources import europepmc as _europepmc  # noqa: E402
from paper_agent.sources import openalex as _openalex  # noqa: E402

# 数据源注册表：唯一一份（此前 tools.py / graph/pipeline.py 各持一份拷贝）。
# 引用方经 paper_agent.sources.SOURCE_MODULES 动态取用，测试可整体替换。
SOURCE_MODULES = {"openalex": _openalex, "europepmc": _europepmc, "arxiv": _arxiv}


def enabled_source_modules(cfg: dict) -> dict:
    """config.yaml sources 节中启用的数据源模块（缺省视为启用）。"""
    source_cfg = cfg.get("sources", {}) or {}
    return {name: module for name, module in SOURCE_MODULES.items()
            if (source_cfg.get(name) or {}).get("enabled", True)}

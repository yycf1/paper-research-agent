"""数据源 client 注册表（OpenAlex / Semantic Scholar / Crossref / DBLP / arXiv / HuggingFace / Europe PMC / CORE）。

约定：
- 每个源模块提供 `search(query, max_results, year_from, proxy, ...) -> list[Paper]` 与 `probe(proxy) -> str`；
- 源不可达（网络屏蔽/限流/HTTP 非 200）统一抛 `SourceUnavailable`，由上层捕获降级，不中断其他源；
- 解析逻辑抽成纯函数（parse_*），便于离线单测。
"""

from __future__ import annotations


class SourceUnavailable(Exception):
    """数据源不可达（网络屏蔽/限流/服务异常）。上层捕获后降级提示。"""


# 子模块反向导入本包的 SourceUnavailable，必须先定义再导入子模块
from paper_agent.sources import arxiv as _arxiv  # noqa: E402
from paper_agent.sources import core_ac as _core  # noqa: E402
from paper_agent.sources import crossref as _crossref  # noqa: E402
from paper_agent.sources import dblp as _dblp  # noqa: E402
from paper_agent.sources import europepmc as _europepmc  # noqa: E402
from paper_agent.sources import huggingface as _huggingface  # noqa: E402
from paper_agent.sources import openalex as _openalex  # noqa: E402
from paper_agent.sources import semanticscholar as _semanticscholar  # noqa: E402

# 数据源注册表（按推荐默认顺序排列）：唯一一份。
SOURCE_MODULES = {
    "openalex": _openalex,
    "semanticscholar": _semanticscholar,
    "crossref": _crossref,
    "dblp": _dblp,
    "arxiv": _arxiv,
    "huggingface": _huggingface,
    "europepmc": _europepmc,
    "core": _core,
}

# 默认启用状态：CORE 未配 Key 时易 401/429，默认关闭，配 Key 或在页面勾选即可启用。
DEFAULT_SOURCE_ENABLED = {
    "openalex": True,
    "semanticscholar": True,
    "crossref": True,
    "dblp": True,
    "arxiv": True,
    "huggingface": True,
    "europepmc": True,
    "core": False,
}

SOURCE_META = {
    "openalex": {"label": "OpenAlex", "desc": "开放学术图谱（含中文期刊与近年被引）", "supports_cjk": True, "optional_key": True},
    "semanticscholar": {"label": "Semantic Scholar", "desc": "全学科检索，含高影响力引用与 OA PDF", "supports_cjk": True, "optional_key": True},
    "crossref": {"label": "Crossref", "desc": "DOI 期刊与会议题录（含中文期刊）", "supports_cjk": True, "optional_key": False},
    "dblp": {"label": "DBLP", "desc": "计算机领域会议与期刊题录", "supports_cjk": False, "optional_key": False},
    "arxiv": {"label": "arXiv", "desc": "预印本库（提供 PDF）", "supports_cjk": False, "optional_key": False},
    "huggingface": {"label": "HF Papers", "desc": "AI 领域近期论文（含社区点赞与 arXiv PDF）", "supports_cjk": False, "optional_key": False},
    "europepmc": {"label": "Europe PMC", "desc": "生物医学与生命科学文献库", "supports_cjk": False, "optional_key": False},
    "core": {"label": "CORE", "desc": "开放获取 PDF 文献库（建议配置 API Key）", "supports_cjk": True, "optional_key": True},
}


def enabled_source_modules(cfg: dict) -> dict:
    """config.yaml / settings.json 中启用的数据源模块。"""
    source_cfg = cfg.get("sources", {}) or {}
    out = {}
    for name, module in SOURCE_MODULES.items():
        raw = source_cfg.get(name)
        if isinstance(raw, bool):
            enabled = raw
        elif isinstance(raw, dict) and "enabled" in raw:
            enabled = bool(raw["enabled"])
        else:
            enabled = DEFAULT_SOURCE_ENABLED.get(name, True)
        if enabled:
            out[name] = module
    return out

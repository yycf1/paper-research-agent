"""统一工具契约：四态 ToolResult + 结果合理性校验 + 工具注册表（MCP 风格 inputSchema）。

设计约定（PLAN.md M5）：
- 所有工具统一返回 ToolResult；调用方按 status 决定重试/降级/报错，不感知底层异常类型；
- 结果进入下游（LLM 上下文/入库）前先过 validate_*，垃圾数据在边界拦截；
- TOOL_REGISTRY 按 MCP 规范描述每个工具（description + inputSchema），为二期 MCP server 打地基。
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any, Callable, Literal

from paper_agent.models import Paper
from paper_agent import sources as source_registry
from paper_agent.sources import SOURCE_MODULES  # noqa: F401  兼容旧导入路径（注册表唯一持有方是 sources）
from paper_agent.sources import SourceUnavailable

ToolStatus = Literal["ok", "retryable_error", "degraded", "fatal"]

# 限流特征：数据源错误消息里的状态码/措辞（各源统一为 "HTTP 429: …"）
_RATE_LIMIT_RE = re.compile(r"429|rate.?limit|too many requests", re.IGNORECASE)


@dataclass
class ToolResult:
    """一次工具调用的统一结果。status 语义：
    - ok：成功，data 可直接使用；
    - retryable_error：暂时性失败（限流/超时），可按 retry_after 重试；
    - degraded：该工具本次不可用（如数据源被屏蔽），跳过不阻塞全局；
    - fatal：参数/用法错误，重试无意义。
    """

    tool: str
    status: ToolStatus
    data: Any = None
    error: str = ""
    retry_after: float | None = None
    meta: dict = field(default_factory=dict)

    @property
    def ok(self) -> bool:
        return self.status == "ok"


def run_tool(
    name: str,
    fn: Callable[[], Any],
    *,
    fatal_errors: tuple[type[BaseException], ...] = (ValueError,),
) -> ToolResult:
    """执行工具函数并包装为 ToolResult。

    异常 → 状态映射：fatal_errors → fatal；SourceUnavailable → degraded
    （HTTP 层已做过一次自动重试，到达这里的源失败按「本次不可用」处理）；
    其余意外异常 → degraded 并保留原始信息（不吞栈）。
    """
    try:
        return ToolResult(tool=name, status="ok", data=fn())
    except fatal_errors as exc:
        return ToolResult(tool=name, status="fatal", error=f"参数或用法错误：{exc}")
    except SourceUnavailable as exc:
        # M15：retryable_error 语义落地——限流（429 等）属暂时性失败，框架层
        # 可按 retry_after 自动重试；其余源故障仍按 degraded 交由上层换路。
        if _RATE_LIMIT_RE.search(str(exc)):
            return ToolResult(tool=name, status="retryable_error", error=str(exc), retry_after=15)
        return ToolResult(tool=name, status="degraded", error=str(exc))
    except Exception as exc:  # 意外异常：按不可用处理但标记 unexpected 供排查
        return ToolResult(
            tool=name, status="degraded", error=f"[unexpected] {type(exc).__name__}: {exc}",
            meta={"unexpected": True},
        )


# ---------------------------------------------------------------------------
# 检索工具：数据源 client 的契约化封装
# ---------------------------------------------------------------------------


def search_source_tool(
    source_name: str,
    *,
    query: str | list[str],
    max_results: int,
    year_from: int | None = None,
    proxy: str = "",
    email: str = "",
    api_key: str = "",
    field: str = "all",
    author: str | None = None,
    sort: str = "relevance",
    year_to: int | None = None,
    oa_only: bool = False,
    offset: int = 0,
) -> ToolResult:
    """在单个数据源上检索论文。degraded = 该源本次不可用（跳过，不阻塞其它源）。

    高级检索条件经统一契约透传：field（all/title/abstract）、author、
    sort（relevance/citations/hot/newest）、year_to、oa_only、offset、api_key；
    各源按自身能力映射，不支持的条件由服务层后过滤兜底。
    """
    if source_name not in source_registry.SOURCE_MODULES:
        return ToolResult(tool="search_papers", status="fatal",
                          error=f"未知数据源：{source_name}")
    if max_results < 1 or max_results > 100:
        return ToolResult(tool="search_papers", status="fatal",
                          error=f"max_results 越界：{max_results}（1~100）")

    def _run() -> list[Paper]:
        module = source_registry.SOURCE_MODULES[source_name]
        kwargs: dict[str, Any] = {
            "proxy": proxy,
            "field": field,
            "author": author,
            "sort": sort,
            "year_to": year_to,
            "oa_only": oa_only,
            "offset": max(0, int(offset)),
        }
        if source_name in ("openalex", "crossref"):
            kwargs["email"] = email
        if source_name in ("openalex", "semanticscholar", "core"):
            kwargs["api_key"] = api_key
        return module.search(query, max_results, year_from, **kwargs)

    result = run_tool("search_papers", _run)
    result.meta["source"] = source_name
    return result


# ---------------------------------------------------------------------------
# 结果合理性校验：垃圾数据在进下游（入库/LLM）前拦截
# ---------------------------------------------------------------------------


def validate_papers(papers: list[Paper], *, current_year: int = 2026) -> list[str]:
    """校验检索结果结构合理性，返回问题列表（空列表 = 通过）。

    每条 issue 以 source_id 开头，便于 filter_valid_papers 按条目过滤。
    """
    issues: list[str] = []
    for p in papers:
        if not p.title.strip():
            issues.append(f"{p.source_id}: 标题为空")
        if not p.source_id or ":" not in p.source_id:
            issues.append(f"{p.source_id!r}: source_id 非法")
        if p.year is not None and not (1900 <= p.year <= current_year + 1):
            issues.append(f"{p.source_id}: 年份越界 {p.year}")
    return issues


def filter_valid_papers(papers: list[Paper], *, current_year: int = 2026) -> tuple[list[Paper], list[str]]:
    """过滤掉结构非法的论文，返回 (合法列表, 问题列表)。入库前的最后一道闸。"""
    clean: list[Paper] = []
    issues: list[str] = []
    for p in papers:
        iss = validate_papers([p], current_year=current_year)
        if iss:
            issues.extend(iss)
        else:
            clean.append(p)
    return clean, issues

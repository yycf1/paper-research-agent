"""下载失败策略：冷却退避、「需手动补充」判定与批量选篇（纯函数，三端共用）。

判定输入只有账本里的失败账（error_code / download_attempts / last_download_at，
见 Library.record_download_attempt），不依赖任务历史——CLI、Web 批量下载与
LangGraph 流水线在任何入口触发都能得到一致结论：

- 瞬时失败（network / rate_limited / 5xx）：15 分钟起指数退避，封顶 7 天；
- 永久失败（来源拒绝 / 无候选）：7 天内不自动重试，避免反复烧请求；
- 「需手动补充」是派生结论而非新状态：无 OA 线索立即提示；拒绝类失败 ≥2 次
  或任意失败 ≥4 次提示；冷却中的瞬时失败不提示（还没到下结论的时候）。

显式重试（用户点击、job retry）表达明确意图，由调用方绕过冷却，不经过本模块。
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

from paper_agent.download import PERMANENT_CODES
from paper_agent.library import PaperRecord

COOLDOWN_BASE = timedelta(minutes=15)
COOLDOWN_CAP = timedelta(days=7)
PERMANENT_RETRY_AFTER = timedelta(days=7)
MANUAL_THRESHOLD_PERMANENT = 2  # 来源拒绝类：第 2 次失败即判定重试无意义
MANUAL_THRESHOLD_ANY = 4        # 任意原因：自动重试穷尽的兜底阈值


def has_fulltext_clue(rec: PaperRecord) -> bool:
    """自动下载有无可下手之处：带全文链接，或来源/DOI 支持补查开放副本。"""
    return bool(rec.paper.pdf_urls) or rec.paper.source in {"openalex", "arxiv"} or bool(rec.paper.doi)


def batch_targets(discovered: list[PaperRecord], failed: list[PaperRecord]) -> tuple[list[PaperRecord], int]:
    """批量下载（`--all`）的选篇：尚未取得全文、且自动下载有下手之处的论文。

    discovered 只取带全文链接的（其余仅摘要，自动跳过并计数）；download_failed
    是未完成而不是终态，冷却到期后应被下一轮批跑重新选中——否则指数退避重试与
    「失败 N 次后提示手动补充」都只能靠用户手动触发。是否仍在冷却由调用方按
    cooldown_remaining 判断。返回 (待下载, 仅摘要的 discovered 数)。
    """
    abstract_only = sum(1 for r in discovered if not r.paper.pdf_urls)
    targets = [r for r in discovered if r.paper.pdf_urls]
    targets += [r for r in failed if has_fulltext_clue(r)]
    return targets, abstract_only


def cooldown_remaining(rec: PaperRecord, now: datetime | None = None) -> timedelta:
    """距下次可自动重试的剩余时间；timedelta(0) 表示可以立即尝试。

    attempts 为 0（从未失败或刚成功）时恒为 0。last_download_at 无法解析时
    按可重试处理——冷却误伤比多试一次的代价高。
    """
    if not rec.download_attempts or not rec.last_download_at:
        return timedelta(0)
    last = _parse_ts(rec.last_download_at)
    if last is None:
        return timedelta(0)
    now = now or datetime.now(UTC)
    if (rec.error_code or "") in PERMANENT_CODES:
        backoff = PERMANENT_RETRY_AFTER
    else:
        # 瞬时与内容类失败共用指数退避；内容类下一轮会先刷新候选再消耗请求
        backoff = min(COOLDOWN_BASE * (2 ** (rec.download_attempts - 1)), COOLDOWN_CAP)
    return max(backoff - (now - last), timedelta(0))


def needs_manual_supplement(rec: PaperRecord) -> tuple[bool, str]:
    """判定是否应提示用户手动补充全文；返回 (是否需要, 原因文案)。

    依据见模块 docstring。已离开下载阶段（downloaded 及之后）恒为不需要；
    手动补充成功的记录失败账已被清零，自然回到「不需要」。
    """
    if rec.status not in {"discovered", "download_failed"}:
        return False, ""
    if rec.status == "discovered" and not rec.download_attempts:
        if not has_fulltext_clue(rec):
            return True, "无开放获取全文线索（无直链、无 DOI、来源不支持副本补查），自动下载无法获取"
        return False, ""
    code = rec.error_code or ""
    if rec.download_attempts >= MANUAL_THRESHOLD_ANY:
        return True, f"已连续 {rec.download_attempts} 次自动下载未成功（{code or '原因未记录'}），建议手动补充"
    if code in PERMANENT_CODES and rec.download_attempts >= MANUAL_THRESHOLD_PERMANENT:
        if code == "no_link":
            return True, "多轮候选刷新后仍未找到开放获取副本，该文可能无公开全文，请手动取得后上传"
        return True, "来源拒绝自动下载（需要订阅或机构认证），重试无法获取，请手动取得全文后上传"
    return False, ""


def _parse_ts(value: str) -> datetime | None:
    try:
        ts = datetime.fromisoformat(value)
    except ValueError:
        return None
    return ts if ts.tzinfo else ts.replace(tzinfo=UTC)

"""下载失败策略：冷却退避、「需手动补充」判定与批量选篇（纯函数，无 IO）。"""
from datetime import UTC, datetime, timedelta

from paper_agent.library import PaperRecord
from paper_agent.models import Paper
from paper_agent.services.download_policy import batch_targets, cooldown_remaining, needs_manual_supplement


def _rec(**overrides) -> PaperRecord:
    paper = Paper(source=overrides.pop("source", "openalex"), source_id="openalex:W1", title="T",
                  pdf_urls=overrides.pop("pdf_urls", ["https://a.org/x.pdf"]),
                  doi=overrides.pop("doi", "10.1/x"))
    fields = {"paper": paper, "status": "download_failed", "pdf_path": None,
              "error": None, "added_at": "2026-01-01T00:00:00+00:00"}
    fields.update(overrides)
    return PaperRecord(**fields)


def test_cooldown_zero_without_failures():
    rec = _rec(status="discovered", download_attempts=0, last_download_at=None)
    assert cooldown_remaining(rec) == timedelta(0)


def test_cooldown_transient_backoff_doubles():
    now = datetime.now(UTC)
    first = _rec(error_code="network", download_attempts=1,
                 last_download_at=(now - timedelta(minutes=10)).isoformat())
    assert timedelta(minutes=4) < cooldown_remaining(first, now) <= timedelta(minutes=5)
    third = _rec(error_code="rate_limited", download_attempts=3,
                 last_download_at=(now - timedelta(hours=2)).isoformat())
    # 15min*2^2=60min，已过 2h → 可立即重试
    assert cooldown_remaining(third, now) == timedelta(0)


def test_cooldown_transient_capped_at_seven_days():
    now = datetime.now(UTC)
    rec = _rec(error_code="network", download_attempts=30,
               last_download_at=now.isoformat())
    assert cooldown_remaining(rec, now) == timedelta(days=7)


def test_cooldown_permanent_waits_seven_days():
    now = datetime.now(UTC)
    rec = _rec(error_code="access_denied", download_attempts=1,
               last_download_at=(now - timedelta(days=3)).isoformat())
    assert cooldown_remaining(rec, now) == timedelta(days=4)


def test_cooldown_unparseable_timestamp_defaults_retryable():
    rec = _rec(error_code="network", download_attempts=2, last_download_at="not-a-date")
    assert cooldown_remaining(rec) == timedelta(0)


def test_needs_manual_immediately_when_no_oa_clue():
    # europepmc 无直链无 DOI 且源不支持副本补查——立即提示；openalex/arxiv 可补查，不算
    rec = _rec(source="europepmc", status="discovered", pdf_urls=[], doi=None)
    needed, reason = needs_manual_supplement(rec)
    assert needed and "无开放获取" in reason
    refreshable = _rec(source="openalex", status="discovered", pdf_urls=[], doi=None)
    assert needs_manual_supplement(refreshable)[0] is False


def test_needs_manual_not_flagged_for_healthy_discovered():
    rec = _rec(status="discovered", download_attempts=0)
    assert needs_manual_supplement(rec) == (False, "")


def test_needs_manual_after_repeated_access_denied():
    rec = _rec(error_code="access_denied", download_attempts=1)
    assert needs_manual_supplement(rec)[0] is False
    rec = _rec(error_code="access_denied", download_attempts=2)
    needed, reason = needs_manual_supplement(rec)
    assert needed and "拒绝" in reason


def test_needs_manual_after_repeated_no_link():
    rec = _rec(status="discovered", error_code="no_link", download_attempts=2)
    needed, reason = needs_manual_supplement(rec)
    assert needed and "开放获取副本" in reason


def test_needs_manual_not_flagged_during_transient_cooldown():
    # 瞬时失败只失败了 1 次：还没到下结论的时候，不骚扰用户
    rec = _rec(error_code="network", download_attempts=1)
    assert needs_manual_supplement(rec)[0] is False


def test_needs_manual_any_reason_after_four_attempts():
    rec = _rec(error_code="network", download_attempts=4)
    needed, reason = needs_manual_supplement(rec)
    assert needed and "4 次" in reason


def test_needs_manual_never_for_processed_papers():
    rec = _rec(status="parsed", error_code="access_denied", download_attempts=9)
    assert needs_manual_supplement(rec) == (False, "")


def test_batch_targets_retry_failed_papers_and_skip_abstract_only():
    """--all 选篇：discovered 只取带链接的；download_failed 是未完成而非终态，重新选中。"""
    new = _rec(status="discovered", download_attempts=0, last_download_at=None)
    abstract_only = _rec(status="discovered", pdf_urls=[], download_attempts=0, last_download_at=None)
    failed = _rec(error_code="rate_limited", download_attempts=1)
    clueless = _rec(source="local", pdf_urls=[], doi=None)  # 无链接、来源不支持补查、无 DOI
    targets, skipped = batch_targets([new, abstract_only], [failed, clueless])
    assert len(targets) == 2 and targets[0] is new and targets[1] is failed
    assert skipped == 1

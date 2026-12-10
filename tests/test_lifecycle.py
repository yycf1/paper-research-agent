"""生命周期阶段规则（services/lifecycle.py）测试：单篇规则逐条验证，全离线。

批处理入口（pipeline / process / CLI）的行为由 test_pipeline / test_process_stages /
test_cli_ingest 覆盖；这里直接驱动 stage 函数，锁定此前四份拷贝各自漂移的规则：
no_link 不降级、解析空结果守卫、产物过期重解析、experiment 复用、报告修复不降级、
indexed 严格语义与索引失败降级。
"""

from __future__ import annotations

import json

import pytest

from paper_agent.download import DownloadError, safe_dirname
from paper_agent.extraction.report import EmptyReportError
from paper_agent.library import Library
from paper_agent.models import Paper
from paper_agent.services import lifecycle as lc
from paper_agent.services.versions import (
    EXPERIMENT_CONTRACT,
    REPORT_CONTRACT,
    save_artifact,
)


def _paper(sid="openalex:W1", title="Paper One", **kw):
    return Paper(source=sid.split(":", 1)[0], source_id=sid, title=title, **kw)


def _cfg(tmp_path):
    return {"data_dir": str(tmp_path / "data"), "proxy": ""}


def _mk_pdf(tmp_path, sid="openalex:W1"):
    p = tmp_path / "data" / "papers" / safe_dirname(sid) / "paper.pdf"
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_bytes(b"%PDF-fake")
    return p


def _md_path(tmp_path, sid="openalex:W1"):
    return tmp_path / "data" / "parsed" / safe_dirname(sid) / "full_text.md"


def _kd(tmp_path, sid="openalex:W1"):
    return tmp_path / "data" / "knowledge" / safe_dirname(sid)


class _FakeStore:
    """无 index_current 方法：任何内容都不命中（每次都会重新入库）。"""

    def __init__(self, *a, **k):
        pass

    def upsert_paper_chunks(self, sid, texts, metas, vectors):
        _FakeStore.saved = (sid, list(texts))

    def count(self):
        return 0


def _seed_parsed(tmp_path, lib, sid="openalex:W1", *, status="parsed", markdown="## 方法\n" + "段落内容。" * 100):
    md = _md_path(tmp_path, sid)
    md.parent.mkdir(parents=True, exist_ok=True)
    md.write_text(markdown, encoding="utf-8")
    lib.upsert_paper(_paper(sid, "T " + sid, abstract="摘要"))
    lib.set_status(sid, status)
    return md


# ---------------------------------------------------------------------------
# download
# ---------------------------------------------------------------------------


def test_download_no_link_keeps_discovered(monkeypatch, tmp_path):
    """no_link 失败保持 discovered（只摘要论文不算错误状态，可人工补全文）。"""
    monkeypatch.setattr(lc, "download_pdf", lambda *a, **k: (_ for _ in ()).throw(
        DownloadError("没有全文候选，当前仅摘要，可上传全文", code="no_link")))
    cfg = _cfg(tmp_path)
    lib = Library(tmp_path / "data" / "library.db")
    try:
        lib.upsert_paper(_paper())  # openalex 源，无 pdf_urls
        result = lc.stage_download("openalex:W1", cfg, lib)
        assert result.status == "failed" and "仅摘要" in result.detail
        rec = lib.get("openalex:W1")
        assert rec.status == "discovered"
    finally:
        lib.close()


def test_download_failure_marks_download_failed(monkeypatch, tmp_path):
    monkeypatch.setattr(lc, "download_pdf", lambda *a, **k: (_ for _ in ()).throw(
        DownloadError("HTTP 403")))
    cfg = _cfg(tmp_path)
    lib = Library(tmp_path / "data" / "library.db")
    try:
        lib.upsert_paper(_paper())
        result = lc.stage_download("openalex:W1", cfg, lib)
        assert result.status == "failed" and "403" in result.detail
        assert lib.get("openalex:W1").status == "download_failed"
    finally:
        lib.close()


def test_download_success_and_skip(monkeypatch, tmp_path):
    monkeypatch.setattr(lc, "download_pdf", lambda paper, d, proxy="": _mk_pdf(tmp_path, paper.source_id))
    cfg = _cfg(tmp_path)
    lib = Library(tmp_path / "data" / "library.db")
    try:
        lib.upsert_paper(_paper())
        result = lc.stage_download("openalex:W1", cfg, lib)
        assert result.status == "ok" and "KB" in result.detail
        rec = lib.get("openalex:W1")
        assert rec.status == "downloaded" and rec.pdf_path
        # 已下载：再次调用跳过
        again = lc.stage_download("openalex:W1", cfg, lib)
        assert again.status == "skipped"
    finally:
        lib.close()


# ---------------------------------------------------------------------------
# parse
# ---------------------------------------------------------------------------


def test_parse_empty_guard(monkeypatch, tmp_path):
    """扫描版守卫：状态留在 downloaded + 指引文案（换文件后可重试）。"""
    monkeypatch.setattr(lc, "extract_markdown", lambda path, **k: "太短")
    cfg = _cfg(tmp_path)
    lib = Library(tmp_path / "data" / "library.db")
    try:
        lib.upsert_paper(_paper())
        lib.set_status("openalex:W1", "downloaded", pdf_path=str(_mk_pdf(tmp_path)))
        result = lc.stage_parse("openalex:W1", cfg, lib)
        assert result.status == "failed" and "近乎为空" in result.detail
        rec = lib.get("openalex:W1")
        assert rec.status == "downloaded" and rec.error and "不支持 OCR" in rec.error
    finally:
        lib.close()


def test_parse_stale_artifact_reparses(monkeypatch, tmp_path):
    """原文变化后：parsed/analyzed 论文的过期产物自动降级重解析。"""
    monkeypatch.setattr(lc, "extract_markdown", lambda path, **k: "## 新版内容\n" + "段落。" * 200)
    cfg = _cfg(tmp_path)
    lib = Library(tmp_path / "data" / "library.db")
    try:
        lib.upsert_paper(_paper())
        lib.set_status("openalex:W1", "analyzed", pdf_path=str(_mk_pdf(tmp_path)))
        result = lc.stage_parse("openalex:W1", cfg, lib)  # md 无 manifest → 视为过期
        assert result.status == "ok"
        assert lib.get("openalex:W1").status == "parsed"
        assert "新版内容" in _md_path(tmp_path).read_text(encoding="utf-8")
    finally:
        lib.close()


def test_parse_missing_pdf_fails_without_status_write(tmp_path):
    cfg = _cfg(tmp_path)
    lib = Library(tmp_path / "data" / "library.db")
    try:
        lib.upsert_paper(_paper())
        lib.set_status("openalex:W1", "downloaded")  # 无 pdf_path
        result = lc.stage_parse("openalex:W1", cfg, lib)
        assert result.status == "failed" and "原文文件缺失" in result.detail
        assert lib.get("openalex:W1").status == "downloaded"
    finally:
        lib.close()


# ---------------------------------------------------------------------------
# analyze
# ---------------------------------------------------------------------------


def test_analyze_repairs_report_preserves_indexed(monkeypatch, tmp_path):
    """M11 修复路径：experiment 未过期只补报告，indexed 不降级、不重复提取。"""
    cfg = _cfg(tmp_path)
    lib = Library(tmp_path / "data" / "library.db")
    try:
        md = _seed_parsed(tmp_path, lib, status="indexed")
        save_artifact(_kd(tmp_path) / "experiment.json",
                      json.dumps({"research_goal": "g", "token_usage": {"prompt": 7, "completion": 3}}),
                      md.read_text(encoding="utf-8"), cfg, EXPERIMENT_CONTRACT)
        (_kd(tmp_path) / "report.md").write_text("\n", encoding="utf-8")  # 历史空报告

        monkeypatch.setattr(lc, "extract_experiment",
                            lambda *a, **k: pytest.fail("experiment 未过期，不应重复提取"))

        def good_report(markdown, chat_fn=None):
            return "# 一句话总结\n" + "完整报告内容。" * 20, {"prompt": 3, "completion": 1}

        monkeypatch.setattr(lc, "generate_report", good_report)
        result = lc.stage_analyze("openalex:W1", cfg, lib)
        assert result.status == "ok" and result.repaired
        assert lib.get("openalex:W1").status == "indexed"  # 不降级
        repaired = (_kd(tmp_path) / "report.md").read_text(encoding="utf-8")
        assert len(repaired.strip()) >= lc.REPORT_MIN_CHARS
    finally:
        lib.close()


def test_analyze_parsed_paper_with_current_experiment_skips_extraction(monkeypatch, tmp_path):
    """报告失败重试（parsed 状态）：experiment.json 未过期即复用，不再花这份 token。"""
    cfg = _cfg(tmp_path)
    lib = Library(tmp_path / "data" / "library.db")
    try:
        md = _seed_parsed(tmp_path, lib, status="parsed")
        save_artifact(_kd(tmp_path) / "experiment.json",
                      json.dumps({"token_usage": {"prompt": 100, "completion": 50}}),
                      md.read_text(encoding="utf-8"), cfg, EXPERIMENT_CONTRACT)

        monkeypatch.setattr(lc, "extract_experiment",
                            lambda *a, **k: pytest.fail("未过期产物应复用"))
        monkeypatch.setattr(lc, "generate_report",
                            lambda md, chat_fn=None: ("# 报告\n" + "内容。" * 30, {"prompt": 10, "completion": 5}))
        result = lc.stage_analyze("openalex:W1", cfg, lib)
        assert result.status == "ok" and result.repaired
        assert result.tokens == 15  # 只计本次报告消耗
        assert lib.get("openalex:W1").status == "analyzed"
    finally:
        lib.close()


def test_analyze_stale_experiment_downgrades_and_redoes(monkeypatch, tmp_path):
    cfg = _cfg(tmp_path)
    lib = Library(tmp_path / "data" / "library.db")
    try:
        _seed_parsed(tmp_path, lib, status="indexed")  # 无 experiment manifest → 过期

        def fake_extract(markdown, chat_fn=None):
            return {"token_usage": {"prompt": 100, "completion": 50}, "confidence": {"goal": "low"}}

        monkeypatch.setattr(lc, "extract_experiment", fake_extract)
        monkeypatch.setattr(lc, "generate_report",
                            lambda md, chat_fn=None: ("# 报告\n" + "内容。" * 30, {"prompt": 10, "completion": 5}))
        result = lc.stage_analyze("openalex:W1", cfg, lib)
        assert result.status == "ok" and result.tokens == 165
        assert result.low_confidence == 1
        assert lib.get("openalex:W1").status == "analyzed"  # 全链重跑后的正常推进
    finally:
        lib.close()


def test_analyze_empty_report_failure_keeps_parsed(monkeypatch, tmp_path):
    monkeypatch.setattr(lc, "extract_experiment",
                        lambda md, chat_fn=None: {"token_usage": {"prompt": 1, "completion": 1}})

    def empty_report(markdown, chat_fn=None):
        raise EmptyReportError("LLM 返回空报告（重试后仍为空）")

    monkeypatch.setattr(lc, "generate_report", empty_report)
    cfg = _cfg(tmp_path)
    lib = Library(tmp_path / "data" / "library.db")
    try:
        _seed_parsed(tmp_path, lib)
        result = lc.stage_analyze("openalex:W1", cfg, lib)
        assert result.status == "failed"
        rec = lib.get("openalex:W1")
        assert rec.status == "parsed" and "分析失败" in (rec.error or "")
    finally:
        lib.close()


def test_analyze_runtime_error_propagates(tmp_path):
    """缺 Key 等环境问题：RuntimeError 向外传播，由入口决定中断策略。"""
    cfg = _cfg(tmp_path)
    lib = Library(tmp_path / "data" / "library.db")
    try:
        _seed_parsed(tmp_path, lib)
        with pytest.raises(RuntimeError, match="未配置"):
            lc.stage_analyze("openalex:W1", cfg, lib, chat_fn=lambda *a, **k: (_ for _ in ()).throw(
                RuntimeError("未配置 LLM API Key")))
        assert lib.get("openalex:W1").status == "parsed"  # 状态未被阶段函数改动
    finally:
        lib.close()


def test_analyze_skips_healthy_analyzed_paper(tmp_path):
    cfg = _cfg(tmp_path)
    lib = Library(tmp_path / "data" / "library.db")
    try:
        md = _seed_parsed(tmp_path, lib, status="analyzed")
        save_artifact(_kd(tmp_path) / "experiment.json", "{}", md.read_text(encoding="utf-8"), cfg, EXPERIMENT_CONTRACT)
        save_artifact(_kd(tmp_path) / "report.md", "# 报告\n" + "内容。" * 40, md.read_text(encoding="utf-8"), cfg, REPORT_CONTRACT)
        result = lc.stage_analyze("openalex:W1", cfg, lib)
        assert result.status == "skipped" and result.detail == "已分析"
    finally:
        lib.close()


# ---------------------------------------------------------------------------
# index
# ---------------------------------------------------------------------------


def _seed_indexable(tmp_path, lib, *, status="analyzed", sid="openalex:W1"):
    md = _seed_parsed(tmp_path, lib, sid=sid, status=status)
    save_artifact(_kd(tmp_path, sid) / "experiment.json", "{}", md.read_text(encoding="utf-8"),
                  _cfg(tmp_path), EXPERIMENT_CONTRACT)
    save_artifact(_kd(tmp_path, sid) / "report.md", "# 报告\n" + "内容。" * 40, md.read_text(encoding="utf-8"),
                  _cfg(tmp_path), REPORT_CONTRACT)
    return md


def test_index_promotes_analyzed_to_indexed(monkeypatch, tmp_path):
    monkeypatch.setattr(lc, "embed", lambda texts, **kw: [[0.0, 1.0] for _ in texts])
    monkeypatch.setattr(lc, "VectorStore", _FakeStore)
    cfg = _cfg(tmp_path)
    lib = Library(tmp_path / "data" / "library.db")
    try:
        _seed_indexable(tmp_path, lib, status="analyzed")
        result = lc.stage_index("openalex:W1", cfg, lib)
        assert result.status == "ok" and result.chunks >= 1
        assert lib.get("openalex:W1").status == "indexed"
    finally:
        lib.close()


def test_index_keeps_parsed_retriable(monkeypatch, tmp_path):
    """分析失败的 parsed 论文：全文照样入索引（RAG 可检索），状态与错误痕迹保留。"""
    monkeypatch.setattr(lc, "embed", lambda texts, **kw: [[0.0, 1.0] for _ in texts])
    monkeypatch.setattr(lc, "VectorStore", _FakeStore)
    cfg = _cfg(tmp_path)
    lib = Library(tmp_path / "data" / "library.db")
    try:
        _seed_parsed(tmp_path, lib, status="parsed")
        lib.set_status("openalex:W1", "parsed", error="分析失败：模型返回坏 JSON")
        result = lc.stage_index("openalex:W1", cfg, lib)
        assert result.status == "ok"
        rec = lib.get("openalex:W1")
        assert rec.status == "parsed" and rec.error  # 不误标 indexed，错误保留
    finally:
        lib.close()


def test_index_failure_downgrades_indexed(monkeypatch, tmp_path):
    monkeypatch.setattr(lc, "embed", lambda texts, **kw: (_ for _ in ()).throw(RuntimeError("embedding offline")))
    monkeypatch.setattr(lc, "VectorStore", _FakeStore)
    cfg = _cfg(tmp_path)
    lib = Library(tmp_path / "data" / "library.db")
    try:
        _seed_indexable(tmp_path, lib, status="indexed")
        result = lc.stage_index("openalex:W1", cfg, lib)
        assert result.status == "failed"
        rec = lib.get("openalex:W1")
        assert rec.status == "analyzed" and "索引失败" in (rec.error or "")
    finally:
        lib.close()


def test_index_abstract_mode_does_not_touch_status(monkeypatch, tmp_path):
    monkeypatch.setattr(lc, "embed", lambda texts, **kw: [[0.0, 1.0] for _ in texts])
    monkeypatch.setattr(lc, "VectorStore", _FakeStore)
    cfg = _cfg(tmp_path)
    lib = Library(tmp_path / "data" / "library.db")
    try:
        lib.upsert_paper(_paper("openalex:W4", "Abstract Only", abstract="摘要内容，可检索。"))
        lib.set_status("openalex:W4", "discovered")
        result = lc.stage_index("openalex:W4", cfg, lib, mode="abstract")
        assert result.status == "ok"
        assert lib.get("openalex:W4").status == "discovered"  # 状态机不被 abstract 索引改变
    finally:
        lib.close()


def test_index_current_hits_skip(monkeypatch, tmp_path):
    """index_current 命中：跳过且不调用 embed；analyzed 仍被推进（先索引后分析时序）。"""
    class _CurrentStore(_FakeStore):
        def index_current(self, sid, signature, expected):
            return True

    monkeypatch.setattr(lc, "embed", lambda texts, **kw: (_ for _ in ()).throw(AssertionError("不应重新嵌入")))
    monkeypatch.setattr(lc, "VectorStore", _CurrentStore)
    cfg = _cfg(tmp_path)
    lib = Library(tmp_path / "data" / "library.db")
    try:
        _seed_indexable(tmp_path, lib, status="analyzed")
        result = lc.stage_index("openalex:W1", cfg, lib)
        assert result.status == "skipped"
        assert lib.get("openalex:W1").status == "indexed"
    finally:
        lib.close()

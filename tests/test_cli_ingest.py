"""CLI 生命周期命令测试（首批）：parse / analyze / index 经 CliRunner 全离线驱动。

此前 cli/ingest.py 是状态机拷贝中唯一零测试的一份；规则已收敛到
services/lifecycle 后，这里验证命令层职责：目标筛选、结果渲染与退出码。
"""

from __future__ import annotations

import json

import pytest
from typer.testing import CliRunner

from paper_agent.cli.core import app
from paper_agent.download import safe_dirname
from paper_agent.library import Library
from paper_agent.models import Paper
from paper_agent.services import lifecycle as lc
from paper_agent.services.versions import EXPERIMENT_CONTRACT, REPORT_CONTRACT, save_artifact

runner = CliRunner()


def _paper(sid="openalex:W1", title="Paper One", **kw):
    return Paper(source=sid.split(":", 1)[0], source_id=sid, title=title, **kw)


def _cfg(monkeypatch, tmp_path):
    """CLI 命令经 load_config 取配置；替换为指向 tmp_path 的最小配置。"""
    import paper_agent.cli.ingest as ingest_mod

    cfg = {"data_dir": str(tmp_path / "data"), "proxy": ""}
    monkeypatch.setattr(ingest_mod, "load_config", lambda: cfg)
    return cfg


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
    def __init__(self, *a, **k):
        pass

    def upsert_paper_chunks(self, sid, texts, metas, vectors):
        _FakeStore.saved = (sid, list(texts))

    def count(self):
        return 0


def _lib(tmp_path):
    return Library(tmp_path / "data" / "library.db")


def test_parse_all_happy_path(monkeypatch, tmp_path):
    cfg = _cfg(monkeypatch, tmp_path)
    monkeypatch.setattr(lc, "extract_markdown", lambda path, **k: "## 方法\n" + "段落内容。" * 100)
    lib = _lib(tmp_path)
    try:
        lib.upsert_paper(_paper())
        lib.set_status("openalex:W1", "downloaded", pdf_path=str(_mk_pdf(tmp_path)))
        result = runner.invoke(app, ["parse", "--all"])
        assert result.exit_code == 0, result.output
        assert "解析完成：1 成功，0 失败" in result.output
        assert lib.get("openalex:W1").status == "parsed"
    finally:
        lib.close()


def test_parse_empty_result_flags_error(monkeypatch, tmp_path):
    cfg = _cfg(monkeypatch, tmp_path)
    monkeypatch.setattr(lc, "extract_markdown", lambda path, **k: "太短")
    lib = _lib(tmp_path)
    try:
        lib.upsert_paper(_paper())
        lib.set_status("openalex:W1", "downloaded", pdf_path=str(_mk_pdf(tmp_path)))
        result = runner.invoke(app, ["parse", "--all"])
        assert result.exit_code == 0
        assert "解析完成：0 成功，1 失败" in result.output
        rec = lib.get("openalex:W1")
        assert rec.status == "downloaded" and rec.error  # 指引写在账本 error 上
    finally:
        lib.close()


def test_analyze_repairs_empty_report(monkeypatch, tmp_path):
    """--all 扫描含 analyzed/indexed 修复：空报告只补报告，状态保留。"""
    cfg = _cfg(monkeypatch, tmp_path)
    lib = _lib(tmp_path)
    try:
        md = _md_path(tmp_path)
        md.parent.mkdir(parents=True, exist_ok=True)
        md.write_text("## 方法\n" + "段落内容。" * 100, encoding="utf-8")
        lib.upsert_paper(_paper())
        lib.set_status("openalex:W1", "analyzed")
        save_artifact(_kd(tmp_path) / "experiment.json",
                      json.dumps({"token_usage": {"prompt": 7, "completion": 3}}),
                      md.read_text(encoding="utf-8"), cfg, EXPERIMENT_CONTRACT)
        (_kd(tmp_path) / "report.md").write_text("\n", encoding="utf-8")

        monkeypatch.setattr(lc, "extract_experiment",
                            lambda *a, **k: pytest.fail("experiment 未过期，不应重复提取"))
        monkeypatch.setattr(lc, "generate_report",
                            lambda md, chat_fn=None: ("# 一句话总结\n" + "完整报告。" * 20,
                                                      {"prompt": 3, "completion": 1}))
        result = runner.invoke(app, ["analyze", "--all"])
        assert result.exit_code == 0, result.output
        assert "其中 1 篇仅补报告" in result.output
        assert lib.get("openalex:W1").status == "analyzed"  # 原状态保留
    finally:
        lib.close()


def test_analyze_missing_key_aborts_batch(monkeypatch, tmp_path):
    """缺 API Key（RuntimeError）：中断整批（退出码 1），账本留下单篇错误。"""
    cfg = _cfg(monkeypatch, tmp_path)

    def no_key(markdown, chat_fn=None):
        raise RuntimeError("未配置 LLM API Key")

    monkeypatch.setattr(lc, "extract_experiment", no_key)
    lib = _lib(tmp_path)
    try:
        md = _md_path(tmp_path)
        md.parent.mkdir(parents=True, exist_ok=True)
        md.write_text("## 方法\n" + "段落内容。" * 100, encoding="utf-8")
        lib.upsert_paper(_paper())
        lib.set_status("openalex:W1", "parsed")
        result = runner.invoke(app, ["analyze", "--all"])
        assert result.exit_code == 1
        assert "未配置" in result.output
        assert lib.get("openalex:W1").status == "parsed"  # 状态未推进，重跑可续
    finally:
        lib.close()


def test_index_promotes_analyzed(monkeypatch, tmp_path):
    """默认目标（parsed/analyzed/indexed）：analyzed 论文索引后推进到 indexed。"""
    cfg = _cfg(monkeypatch, tmp_path)
    monkeypatch.setattr(lc, "embed", lambda texts, **kw: [[0.0, 1.0] for _ in texts])
    monkeypatch.setattr(lc, "VectorStore", _FakeStore)
    lib = _lib(tmp_path)
    try:
        md = _md_path(tmp_path)
        md.parent.mkdir(parents=True, exist_ok=True)
        md.write_text("## 方法\n" + "段落内容。" * 100, encoding="utf-8")
        lib.upsert_paper(_paper())
        lib.set_status("openalex:W1", "analyzed")
        save_artifact(_kd(tmp_path) / "experiment.json", "{}", md.read_text(encoding="utf-8"),
                      cfg, EXPERIMENT_CONTRACT)
        save_artifact(_kd(tmp_path) / "report.md", "# 报告\n" + "内容。" * 40, md.read_text(encoding="utf-8"),
                      cfg, REPORT_CONTRACT)
        result = runner.invoke(app, ["index"])
        assert result.exit_code == 0, result.output
        assert "索引完成：1 篇入库" in result.output
        assert lib.get("openalex:W1").status == "indexed"
    finally:
        lib.close()

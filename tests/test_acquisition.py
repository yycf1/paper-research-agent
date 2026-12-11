"""保存后下载编排：真实临时账本，网络边界替换；不调用模型。"""
from pathlib import Path

from paper_agent.library import Library
from paper_agent.models import Paper
from paper_agent.services import acquisition as acq


def test_download_only_selected_and_keep_partial_failures(tmp_path, monkeypatch):
    lib = Library(tmp_path / "library.db")
    # download_workers=1 固定串行：本用例断言逐篇处理顺序；并发行为另有专测
    cfg = {"data_dir": str(tmp_path / "data"), "pipeline": {"download_workers": 1}}
    for sid in ["local:success", "local:failed", "local:no-link", "local:cached", "local:unselected"]:
        lib.upsert_paper(Paper(source="local", source_id=sid, title=sid,
                               pdf_urls=[] if sid.endswith("no-link") else ["https://example.org/file.pdf"]))
    cached = tmp_path / "cached.docx"
    from docx import Document
    document = Document()
    document.add_paragraph("Original cached document fixture")
    document.save(cached)
    lib.set_status("local:cached", "indexed", pdf_path=str(cached))
    calls = []

    def download(paper, *args, **kwargs):
        calls.append(paper.source_id)
        if paper.source_id == "local:failed":
            raise RuntimeError("HTTP 403 source refused")
        path = tmp_path / "downloaded.pdf"
        path.write_bytes(b"boundary fixture")
        return path

    monkeypatch.setattr(acq, "download_pdf", download)
    progress = {}
    try:
        acq.download_selected_papers(["local:success", "local:failed", "local:no-link", "local:cached", "local:success"], cfg, lib, progress)
        assert calls == ["local:success", "local:failed"]
        assert progress["completed"] == progress["total"] == 4
        assert [row["status"] for row in progress["items"]] == ["saved", "failed", "no_link", "already_saved"]
        assert lib.get("local:success").status == "downloaded"
        assert Path(lib.get("local:success").pdf_path).is_file()
        assert lib.get("local:failed").status == "download_failed"
        assert lib.get("local:no-link").status == "discovered"
        assert lib.get("local:unselected").status == "discovered"
        assert lib.get("local:cached").status == "indexed"
    finally:
        lib.close()


def test_missing_record_is_not_recreated(tmp_path, monkeypatch):
    lib = Library(tmp_path / "library.db")
    try:
        result = {}
        acq.download_selected_papers(["local:removed"], {}, lib, result)
        assert result["items"][0]["status"] == "missing"
        assert lib.get("local:removed") is None
    finally:
        lib.close()


def test_cooldown_skips_request_and_bypass_overrides(tmp_path, monkeypatch):
    lib = Library(tmp_path / "library.db")
    cfg = {"data_dir": str(tmp_path / "data"), "pipeline": {"download_workers": 1}}
    lib.upsert_paper(Paper(source="openalex", source_id="openalex:W1", title="t",
                           pdf_urls=["https://a.org/x.pdf"]))
    lib.record_download_attempt("openalex:W1", ok=False, code="network")
    calls = []

    def fail_if_called(*args, **kwargs):
        calls.append(args)
        raise AssertionError("冷却中的论文不应发起下载请求")

    monkeypatch.setattr(acq, "download_pdf", fail_if_called)

    def succeed(paper, papers_dir, **kwargs):
        out = papers_dir / f"{paper.source_id.replace(':', '_')}.pdf"
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_bytes(b"%PDF-1.4 fixture")
        return out

    progress = {}
    try:
        acq.download_selected_papers(["openalex:W1"], cfg, lib, progress)
        assert progress["items"][0]["status"] == "cooldown"
        assert calls == []  # 冷却中的论文不发起请求

        monkeypatch.setattr(acq, "download_pdf", succeed)
        acq.download_selected_papers(["openalex:W1"], cfg, lib, progress, bypass_cooldown=True)
        assert progress["items"][0]["status"] == "saved"  # 显式重试绕过冷却
    finally:
        lib.close()


def test_failure_counters_and_needs_manual_flag(tmp_path, monkeypatch):
    from paper_agent.download import DownloadError

    lib = Library(tmp_path / "library.db")
    cfg = {"data_dir": str(tmp_path / "data"), "pipeline": {"download_workers": 1}}
    denied = Paper(source="openalex", source_id="openalex:W9", title="denied",
                   pdf_urls=["https://a.org/y.pdf"])
    recovering = Paper(source="openalex", source_id="openalex:W8", title="ok",
                       pdf_urls=["https://a.org/z.pdf"])
    lib.upsert_paper(denied)
    lib.upsert_paper(recovering)
    # 已各失败一次：denied 是 access_denied（第 2 次将触发手动提示），W8 将成功并清零
    lib.record_download_attempt("openalex:W9", ok=False, code="access_denied")
    lib.record_download_attempt("openalex:W8", ok=False, code="network")

    def download(paper, papers_dir, **kwargs):
        if paper.source_id == "openalex:W9":
            raise DownloadError("HTTP 403", code="access_denied")
        out = papers_dir / f"{paper.source_id.replace(':', '_')}.pdf"
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_bytes(b"%PDF-1.4 fixture")
        return out

    monkeypatch.setattr(acq, "download_pdf", download)
    progress = {}
    try:
        # W9 刚失败过 access_denied（处于 7 天冷却），走显式重试路径绕过冷却
        acq.download_selected_papers(["openalex:W9", "openalex:W8"], cfg, lib, progress,
                                     bypass_cooldown=True)
        by_sid = {row["source_id"]: row for row in progress["items"]}
        assert by_sid["openalex:W9"]["status"] == "failed"
        assert by_sid["openalex:W9"]["needs_manual"] is True
        assert "拒绝" in by_sid["openalex:W9"]["manual_reason"]
        assert by_sid["openalex:W8"]["status"] == "saved"
        assert "needs_manual" not in by_sid["openalex:W8"] or not by_sid["openalex:W8"]["needs_manual"]
        denied_rec = lib.get("openalex:W9")
        assert denied_rec.download_attempts == 2 and denied_rec.error_code == "access_denied"
        ok_rec = lib.get("openalex:W8")
        assert ok_rec.download_attempts == 0 and ok_rec.error_code is None
    finally:
        lib.close()


def test_concurrent_batch_downloads_in_parallel(tmp_path, monkeypatch):
    import threading
    import time

    lib = Library(tmp_path / "library.db")
    cfg = {"data_dir": str(tmp_path / "data"), "pipeline": {"download_workers": 3}}
    ids = [f"openalex:W{i}" for i in range(5)]
    for sid in ids:
        lib.upsert_paper(Paper(source="openalex", source_id=sid, title=sid,
                               pdf_urls=[f"https://a.org/{sid}.pdf"]))
    lock = threading.Lock()
    live = {"now": 0, "peak": 0}

    def download(paper, papers_dir, **kwargs):
        with lock:
            live["now"] += 1
            live["peak"] = max(live["peak"], live["now"])
        time.sleep(0.15)
        with lock:
            live["now"] -= 1
        out = papers_dir / f"{paper.source_id.replace(':', '_')}.pdf"
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_bytes(b"%PDF-1.4 fixture")
        return out

    monkeypatch.setattr(acq, "download_pdf", download)
    progress = {}
    try:
        acq.download_selected_papers(ids, cfg, lib, progress)
        assert live["peak"] >= 2  # 串行实现 peak 恒为 1
        assert all(row["status"] == "saved" for row in progress["items"])
        assert all(r.status == "downloaded" for r in [lib.get(sid) for sid in ids])
    finally:
        lib.close()

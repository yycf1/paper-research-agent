"""Web API 测试：TestClient 全离线（monkeypatch 外部 IO 与 LLM）。"""

from __future__ import annotations

import time

from fastapi.testclient import TestClient

from paper_agent.library import Library
from paper_agent.models import Paper
from paper_agent.server import deps
from paper_agent.server.app import create_app


def _paper(sid: str, title: str, *, doi=None) -> Paper:
    return Paper(
        source=sid.split(":", 1)[0], source_id=sid, title=title,
        doi=doi, pdf_urls=["http://x/a.pdf"], abstract="摘要内容",
    )


class _FakeStore:
    def __init__(self, path):
        pass

    def count(self):
        return 7


def _seed(tmp_path) -> Library:
    lib = Library(tmp_path / "data" / "library.db")
    lib.upsert_paper(_paper("openalex:W1", "Graph Neural Survey", doi="10.1/1"))
    lib.upsert_paper(_paper("openalex:W2", "Cooking With Neural Sparks"))
    lib.set_status("openalex:W1", "parsed")
    return lib


def _client(monkeypatch, tmp_path) -> TestClient:
    cfg = {"data_dir": str(tmp_path / "data"), "proxy": "", "sources": {}}
    monkeypatch.setattr(deps, "load_config", lambda: cfg)
    monkeypatch.setattr(deps, "VectorStore", _FakeStore)
    return TestClient(create_app())


def test_status_endpoint(monkeypatch, tmp_path):
    _seed(tmp_path)
    client = _client(monkeypatch, tmp_path)
    r = client.get("/api/status")
    assert r.status_code == 200
    data = r.json()
    assert data["total"] == 2
    assert data["counts"] == {"parsed": 1, "discovered": 1}
    assert data["vector_chunks"] == 7
    assert client.get("/api/health").json()["ok"] is True


def test_papers_list_filter(monkeypatch, tmp_path):
    _seed(tmp_path)
    client = _client(monkeypatch, tmp_path)
    r = client.get("/api/papers", params={"status": "parsed"})
    assert [p["source_id"] for p in r.json()["papers"]] == ["openalex:W1"]
    r = client.get("/api/papers", params={"q": "cooking"})
    assert [p["source_id"] for p in r.json()["papers"]] == ["openalex:W2"]
    assert r.json()["papers"][0]["abstract"] == ""  # 列表不带摘要内容（省流量）


def test_local_file_presence_is_not_download_link(monkeypatch, tmp_path):
    lib = _seed(tmp_path)
    document = tmp_path / "local.docx"
    document.write_bytes(b"original fixture")
    lib.set_status("openalex:W1", "downloaded", pdf_path=str(document))
    lib.close()
    client = _client(monkeypatch, tmp_path)
    rows = {p["source_id"]: p for p in client.get("/api/papers").json()["papers"]}
    assert rows["openalex:W2"]["has_pdf"] is True
    assert rows["openalex:W2"]["has_local_file"] is False
    assert rows["openalex:W1"]["has_local_file"] is True
    document.unlink()
    rows = {p["source_id"]: p for p in client.get("/api/papers").json()["papers"]}
    assert rows["openalex:W1"]["has_local_file"] is False


def test_paper_detail_404_and_full(monkeypatch, tmp_path):
    lib = _seed(tmp_path)
    lib.close()
    client = _client(monkeypatch, tmp_path)
    assert client.get("/api/papers/openalex:NOPE").status_code == 404
    r = client.get("/api/papers/openalex:W1")
    assert r.status_code == 200
    data = r.json()
    assert data["title"] == "Graph Neural Survey"
    assert data["abstract"] == "摘要内容"
    assert data["experiment"] is None  # 尚未分析


def test_search_preview_and_ingest(monkeypatch, tmp_path):
    """检索预览不写库；选中入库生效，重复候选带标记。"""
    lib = _seed(tmp_path)
    client = _client(monkeypatch, tmp_path)

    from paper_agent.services.search import Candidate, PreviewResult

    dup_paper = _paper("openalex:W1", "Graph Neural Survey", doi="10.1/1")  # 库内已有
    fresh = _paper("openalex:W9", "Fresh GNN Paper")

    def fake_sources(query, *, lib, cfg, **kwargs):
        assert query == "gnn"
        return PreviewResult(
            candidates=[Candidate(paper=dup_paper, duplicate_of="openalex:W1"),
                        Candidate(paper=fresh, duplicate_of=None)],
            total_hits=2,
            notes=["note1"],
            plan={"topics": ["gnn"], "optimized": True},
            source_hits={"openalex": 2},
        )

    monkeypatch.setattr(deps, "search_sources", fake_sources)
    r = client.post("/api/search", json={"query": "gnn"})
    assert r.status_code == 200
    data = r.json()
    assert data["total_hits"] == 2 and data["optimized"] is True
    assert data["candidates"][0]["duplicate_of"] == "openalex:W1"
    assert data["candidates"][1]["duplicate_of"] is None
    # 预览不写库：库里没有 W9
    assert lib.get("openalex:W9") is None

    # 入库所选（含一个重复项：幂等合并）
    r2 = client.post("/api/papers/ingest", json={
        "tag": "gnn 调研",
        "papers": [
            {"source": "openalex", "source_id": "openalex:W9", "title": "Fresh GNN Paper"},
            {"source": "openalex", "source_id": "openalex:W1", "title": "Graph Neural Survey", "doi": "10.1/1"},
        ],
    })
    assert r2.status_code == 200
    out = r2.json()
    assert out["ingested"] == 1 and out["duplicates"] == 1
    rec = lib.get("openalex:W9")
    assert rec is not None and rec.tag == "gnn 调研"  # 入库时打分组标签
    # 非法源名 → 400
    def bad_sources(query, **k):
        raise ValueError("未知数据源：foo")

    monkeypatch.setattr(deps, "search_sources", bad_sources)
    assert client.post("/api/search", json={"query": "x"}).status_code == 400
    lib.close()


def test_ingest_download_is_explicit_and_runs_without_analysis(monkeypatch, tmp_path):
    from paper_agent.services import acquisition as acq

    lib = _seed(tmp_path)
    lib.close()
    client = _client(monkeypatch, tmp_path)
    calls = []

    def forbidden(*args, **kwargs):
        raise AssertionError("保存并下载不得进入模型分析流水线")

    def download(paper, directory, **kwargs):
        calls.append(paper.source_id)
        target = directory / "test-download.pdf"
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(b"download boundary fixture")
        return target

    monkeypatch.setattr(deps, "process_paper", forbidden)
    monkeypatch.setattr(deps, "run_pipeline", forbidden)
    monkeypatch.setattr(acq, "download_pdf", download)
    payload = {"papers": [{"source": "local", "source_id": "local:new", "title": "New download",
                           "pdf_urls": ["https://example.org/paper.pdf"]}]}
    saved = client.post("/api/papers/ingest", json=payload).json()
    assert saved["download_job"] is None and calls == []
    assert client.get("/api/papers/local:new").json()["status"] == "discovered"
    started = client.post("/api/papers/ingest", json={**payload, "download_fulltext": True}).json()
    assert started["duplicates"] == 1
    job = started["download_job"]
    for _ in range(80):
        job = client.get("/api/jobs/" + job["id"]).json()
        if job["status"] != "running":
            break
        time.sleep(0.02)
    assert job["status"] == "done" and job["result"]["items"][0]["status"] == "saved"
    assert calls == ["local:new"]
    detail = client.get("/api/papers/local:new").json()
    assert detail["has_local_file"] is True and detail["status"] == "downloaded"
    assert detail["experiment"] is None and detail["report"] is None


def test_ingest_download_with_real_local_http_pdf(monkeypatch, tmp_path):
    import threading
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

    import pymupdf

    with pymupdf.open() as doc:
        doc.new_page().insert_text((72, 72), "Original save-and-download fixture")
        payload = doc.tobytes()

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            self.send_response(200)
            self.send_header("Content-Type", "application/pdf")
            self.send_header("Content-Length", str(len(payload)))
            self.end_headers()
            self.wfile.write(payload)

        def log_message(self, *args):
            pass

    monkeypatch.setenv("NO_PROXY", "127.0.0.1")
    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        lib = _seed(tmp_path)
        lib.close()
        client = _client(monkeypatch, tmp_path)
        reply = client.post("/api/papers/ingest", json={"download_fulltext": True, "papers": [{
            "source": "local", "source_id": "local:http-pdf", "title": "Original HTTP fixture",
            "pdf_urls": [f"http://127.0.0.1:{server.server_port}/paper.pdf"],
        }]}).json()
        job = reply["download_job"]
        for _ in range(100):
            job = client.get("/api/jobs/" + job["id"]).json()
            if job["status"] != "running":
                break
            time.sleep(0.02)
        assert job["status"] == "done" and job["result"]["items"][0]["status"] == "saved"
        detail = client.get("/api/papers/local:http-pdf").json()
        assert detail["has_local_file"] is True and detail["status"] == "downloaded"
        with pymupdf.open(tmp_path / "data/papers/local_http-pdf/paper.pdf") as saved:
            assert "Original save-and-download fixture" in saved[0].get_text()
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=2)


def test_tags_facet(monkeypatch, tmp_path):
    lib = _seed(tmp_path)
    lib.upsert_paper(_paper("local:U1", "Uploaded Doc"), tag="本地上传")
    lib.close()
    client = _client(monkeypatch, tmp_path)
    data = client.get("/api/tags").json()
    assert data["tags"] == [{"name": "本地上传", "count": 1}]
    assert data["sources"]["openalex"] == 2
    # tag 过滤
    r = client.get("/api/papers", params={"tag": "本地上传"})
    assert [p["source_id"] for p in r.json()["papers"]] == ["local:U1"]


def test_delete_paper(monkeypatch, tmp_path):
    _seed(tmp_path)
    client = _client(monkeypatch, tmp_path)

    def fake_delete(sid, *, cfg, lib):
        return lib.delete(sid)

    monkeypatch.setattr(deps, "delete_paper", fake_delete)
    assert client.delete("/api/papers/openalex:W2").json()["ok"] is True
    lib = Library(tmp_path / "data" / "library.db")
    try:
        assert lib.get("openalex:W2") is None
        assert lib.get("openalex:W1") is not None  # 其他论文不受影响
    finally:
        lib.close()
    assert client.delete("/api/papers/openalex:NOPE").status_code == 404


def test_upload_paper(monkeypatch, tmp_path):
    lib = _seed(tmp_path)
    lib.close()
    client = _client(monkeypatch, tmp_path)

    def fake_import(path, *, cfg, lib, tag="本地上传"):
        from paper_agent.models import Paper

        paper = Paper(source="local", source_id="local:test-aabbccdd", title="My Local Paper")
        lib.upsert_paper(paper, tag=tag)
        lib.set_status("local:test-aabbccdd", "downloaded", pdf_path=str(path))
        return lib.get("local:test-aabbccdd"), True

    monkeypatch.setattr(deps, "import_local_file", fake_import)
    r = client.post("/api/papers/upload", files={"file": ("my paper.pdf", b"%PDF-fake", "application/pdf")})
    assert r.status_code == 201
    data = r.json()
    assert data["is_new"] is True
    assert data["paper"]["source_id"] == "local:test-aabbccdd"
    assert data["paper"]["status"] == "downloaded"


def test_ask_endpoint(monkeypatch, tmp_path):
    _seed(tmp_path).close()
    client = _client(monkeypatch, tmp_path)

    class _Hit:
        def __init__(self, pid, section):
            self.paper_id, self.section, self.title, self.page = pid, section, "T", 3
            self.text, self.distance = "chunk", 0.1
            self.chunk_id = ""

    def fake_answer(question, *, retriever, k=8, paper_id=None, **kw):
        return "答案 [1]", [_Hit("openalex:W1", "methods"), _Hit("openalex:W1", "methods")]

    monkeypatch.setattr(deps, "answer_question", fake_answer)
    r = client.post("/api/ask", json={"question": "用了什么方法？"})
    assert r.status_code == 200
    data = r.json()
    assert data["answer"].startswith("答案")
    assert len(data["sources"]) == 1  # 同论文同章节收敛
    assert data["sources"][0]["paper_id"] == "openalex:W1"


def test_ask_multiple_papers_and_answer_metadata(monkeypatch, tmp_path):
    _seed(tmp_path).close()
    client = _client(monkeypatch, tmp_path)

    def answer(question, *, retriever, k, trace, paper_ids):
        assert paper_ids == ["openalex:W1", "openalex:W2"]
        trace.update(answer_status="no_hits", citation_check=None,
                     retrieval={"notes": ["向量检索不可用，本次降级为 BM25 关键词检索。"]})
        return "本次未召回", []

    monkeypatch.setattr(deps, "answer_question", answer)
    response = client.post("/api/ask", json={"question": "methods", "paper_ids": ["W1", "W2"]})
    assert response.status_code == 200
    assert response.json()["answer_status"] == "no_hits"
    assert response.json()["retrieval_notes"]
    assert client.post("/api/ask", json={"question": "q", "paper_ids": []}).status_code == 422
    assert client.post("/api/ask", json={"question": "q", "paper_id": "W1", "paper_ids": ["W2"]}).status_code == 400


def test_direct_comparison_uses_selected_papers_without_answer_model(monkeypatch, tmp_path):
    from types import SimpleNamespace

    from paper_agent.rag.vectorstore import Hit

    _seed(tmp_path).close()
    client = _client(monkeypatch, tmp_path)
    seen = []

    def retrieve(query, *, k, paper_id):
        seen.append(paper_id)
        return [Hit(paper_id, "T", "Method", 1, "graph evidence", 0.1, chunk_id=paper_id + "::0")]

    monkeypatch.setattr(deps, "retriever", lambda: SimpleNamespace(store=SimpleNamespace(count=lambda: 2), retrieve=retrieve))
    response = client.post("/api/compare", json={"topic": "metrics", "paper_ids": ["W1", "W2"]})
    assert response.status_code == 200
    assert seen == ["openalex:W1", "openalex:W2"]
    assert response.json()["comparability"]["ranking_allowed"] is False
    assert client.post("/api/compare", json={"topic": "q", "paper_ids": ["W1", "W1"]}).status_code == 400
    assert client.post("/api/compare", json={"topic": "q", "paper_ids": ["W1", "missing"]}).status_code == 400


def test_chat_endpoint(monkeypatch, tmp_path):
    lib = _seed(tmp_path)
    lib.close()
    client = _client(monkeypatch, tmp_path)

    class _Reply:
        intent, reply, understanding = "status", "库里有 2 篇", "库状态（LLM）"
        notes, new_papers, sources = [], [], []
        routing, telemetry, answer_status = {}, {}, ''

    monkeypatch.setattr(deps, "handle_message", lambda msg, **k: _Reply())
    r = client.post("/api/chat", json={"message": "看看状态"})
    assert r.status_code == 200
    assert r.json()["intent"] == "status"
    # 校验失败：空消息 → 422
    assert client.post("/api/chat", json={"message": ""}).status_code == 422


def test_chat_endpoint_persists_session(monkeypatch, tmp_path):
    lib = _seed(tmp_path)
    lib.close()
    client = _client(monkeypatch, tmp_path)

    class _Reply:
        intent, reply, understanding = "status", "库里有 2 篇", "库状态（LLM）"
        notes, new_papers, sources = [], [], []
        routing, telemetry, answer_status = {}, {}, ''

    monkeypatch.setattr(deps, "handle_message", lambda msg, **k: _Reply())
    r = client.post("/api/chat", json={"message": "看看状态"})
    assert r.status_code == 200
    data = r.json()
    assert data["intent"] == "status"
    sid = data["session_id"]  # 未带 session_id 时自动创建会话
    # 校验失败：空消息 → 422
    assert client.post("/api/chat", json={"message": ""}).status_code == 422

    # 会话出现在列表，消息已持久化
    sessions = client.get("/api/sessions").json()["sessions"]
    assert [s["id"] for s in sessions] == [sid]
    assert sessions[0]["message_count"] == 2
    msgs = client.get(f"/api/sessions/{sid}/messages").json()["messages"]
    assert [m["role"] for m in msgs] == ["user", "assistant"]
    assert msgs[1]["intent"] == "status"

    # 继续在同一会话发言；history 作为语境传给 handle_message
    seen = {}

    def _capture(msg, **kwargs):
        seen["history"] = kwargs.get("history")
        seen["allow_ingest"] = kwargs.get("allow_ingest")
        return _Reply()

    monkeypatch.setattr(deps, "handle_message", _capture)
    r2 = client.post("/api/chat", json={"message": "详细说说", "session_id": sid})
    assert r2.json()["session_id"] == sid
    assert seen["history"] and seen["history"][0] == ("看看状态", "库里有 2 篇")
    assert seen["allow_ingest"] is False

    # 不存在的会话 → 404；删除后历史消失
    assert client.post("/api/chat", json={"message": "x", "session_id": "nope"}).status_code == 404
    assert client.delete(f"/api/sessions/{sid}").status_code == 200
    assert client.get(f"/api/sessions/{sid}/messages").status_code == 404
    assert client.get("/api/sessions").json()["sessions"] == []


def test_run_job_lifecycle(monkeypatch, tmp_path):
    _seed(tmp_path).close()
    client = _client(monkeypatch, tmp_path)

    def fake_pipeline(query, params):
        return {
            "stats": {"new": 2, "downloaded": 1, "selected_n": 2},
            "notes": ["n1"],
            "selected": ["openalex:W1", "openalex:W2"],
        }

    monkeypatch.setattr(deps, "run_pipeline", fake_pipeline)
    r = client.post("/api/jobs/run", json={"query": "gnn"})
    assert r.status_code == 202
    job = r.json()
    assert job["status"] in ("running", "done")  # fake 立即完成也算合法时序

    for _ in range(50):  # 轮询等后台线程完成
        job = client.get(f"/api/jobs/{job['id']}").json()
        if job["status"] != "running":
            break
        time.sleep(0.05)
    assert job["status"] == "done"
    assert job["result"]["stats"]["new"] == 2
    assert client.get("/api/jobs/no-such-id").status_code == 404


def test_process_paper_job(monkeypatch, tmp_path):
    _seed(tmp_path).close()
    client = _client(monkeypatch, tmp_path)

    def fake_process(sid, cfg, lib, *, progress=None):
        return {"source_id": sid, "final_status": "indexed",
                "stages": [{"stage": "download", "label": "下载全文", "status": "ok",
                            "detail": "ok", "duration_ms": 12}]}

    monkeypatch.setattr(deps, "process_paper", fake_process)
    r = client.post("/api/papers/openalex:W1/process")
    assert r.status_code == 202
    job = r.json()
    for _ in range(50):
        job = client.get(f"/api/jobs/{job['id']}").json()
        if job["status"] != "running":
            break
        time.sleep(0.05)
    assert job["status"] == "done"
    assert job["result"]["final_status"] == "indexed"
    assert client.post("/api/papers/openalex:NOPE/process").status_code == 404


def test_process_job_streams_stages(monkeypatch, tmp_path):
    """处理任务的 stages 经 job.result 原地更新，任务运行中轮询即可见（透明化回归）。"""
    _seed(tmp_path).close()
    client = _client(monkeypatch, tmp_path)

    def fake_process(sid, cfg, lib, *, progress=None):
        st = {"stage": "download", "label": "下载全文", "status": "running",
              "detail": "", "duration_ms": 0}
        if progress is not None:
            progress([st])
        time.sleep(0.4)  # 留出「任务在跑」的窗口供轮询观察
        st["status"] = "ok"
        if progress is not None:
            progress([st])
        return {"source_id": sid, "final_status": "downloaded", "stages": [st]}

    monkeypatch.setattr(deps, "process_paper", fake_process)
    job = client.post("/api/papers/openalex:W1/process").json()
    saw_running = False
    for _ in range(60):
        cur = client.get(f"/api/jobs/{job['id']}").json()
        stages = cur["result"].get("stages") or []
        if cur["status"] == "running" and stages and stages[0]["status"] == "running":
            saw_running = True
            break
        if cur["status"] != "running":
            break
        time.sleep(0.05)
    assert saw_running, "任务运行中轮询应能看到 running 阶段（旧版只能看到空结果）"


def test_plan_paper_endpoint(monkeypatch, tmp_path):
    """复现规划端点：成功返回方案；未知论文 404；未分析论文 400。"""
    _seed(tmp_path).close()  # W1 是 parsed，无 experiment.json
    client = _client(monkeypatch, tmp_path)

    def fake_plan(sid, *, cfg, lib):
        return "## 复现目标\n对齐指标。", {"prompt": 10, "completion": 5}

    monkeypatch.setattr(deps, "generate_repro_plan", fake_plan)
    r = client.post("/api/papers/openalex:W1/plan")
    assert r.status_code == 200
    assert r.json()["repro_plan"].startswith("## 复现目标")
    assert client.post("/api/papers/openalex:NOPE/plan").status_code == 404

    def fail_plan(sid, *, cfg, lib):
        raise ValueError("尚未生成实验知识（experiment.json）：先运行 pa analyze 或「一键处理」")

    monkeypatch.setattr(deps, "generate_repro_plan", fail_plan)
    assert client.post("/api/papers/openalex:W1/plan").status_code == 400


def test_delete_job(monkeypatch, tmp_path):
    """任务记录删除：已结束可删（jobs.db 行同步移除）、running 拒绝、未知 404。"""
    _seed(tmp_path).close()
    client = _client(monkeypatch, tmp_path)
    from paper_agent.server import jobs as jobs_mod

    registry = jobs_mod.registry_for({"data_dir": str(tmp_path / "data")})
    done = jobs_mod.Job(id="job-done-1", kind="download_papers", status="done",
                        result={"source_ids": [], "items": []}, started_at=1.0, finished_at=2.0)
    running = jobs_mod.Job(id="job-run-1", kind="process_paper", status="running",
                           result={"source_id": "openalex:W1"}, started_at=3.0)
    registry.save(done)
    registry.save(running)

    assert client.delete("/api/jobs/job-done-1").status_code == 200
    assert registry.get("job-done-1") is None  # 内存表已移除
    # jobs.db 行也同步移除：新注册表（模拟重启）不再读回这条记录
    fresh = jobs_mod.JobRegistry(tmp_path / "data" / "jobs.db")
    assert fresh.get("job-done-1") is None

    assert client.delete("/api/jobs/job-run-1").status_code == 409
    assert registry.get("job-run-1") is not None
    assert client.delete("/api/jobs/no-such").status_code == 404


# ---------------------------------------------------------------------------
# 分组管理（M13）：tags CRUD 与论文归类
# ---------------------------------------------------------------------------


def test_tags_list_includes_empty_groups(monkeypatch, tmp_path):
    lib = _seed(tmp_path)
    lib.upsert_paper(_paper("openalex:W3", "Tagged Paper"), tag="检索主题")
    lib.create_group("空分组")
    lib.close()
    client = _client(monkeypatch, tmp_path)
    data = client.get("/api/tags").json()
    tags = {t["name"]: t["count"] for t in data["tags"]}
    assert tags == {"检索主题": 1, "空分组": 0}


def test_tag_crud_endpoints(monkeypatch, tmp_path):
    _seed(tmp_path).close()
    client = _client(monkeypatch, tmp_path)

    # 创建：201 / 重复 409 / 空名 400
    assert client.post("/api/tags", json={"name": "新组"}).status_code == 201
    assert client.post("/api/tags", json={"name": "新组"}).status_code == 409
    assert client.post("/api/tags", json={"name": "  "}).status_code == 400

    # 重命名：论文标签同步；不存在 404；目标冲突 409
    client.patch("/api/papers/openalex:W1", json={"tag": "新组"})
    r = client.patch("/api/tags/新组", json={"name": "改名组"})
    assert r.status_code == 200
    assert client.get("/api/papers/openalex:W1").json()["tag"] == "改名组"
    assert client.patch("/api/tags/不存在", json={"name": "x"}).status_code == 404
    client.post("/api/tags", json={"name": "另一组"})
    assert client.patch("/api/tags/改名组", json={"name": "另一组"}).status_code == 409

    # 删除：论文回未分组；不存在 404
    r = client.delete("/api/tags/改名组")
    assert r.status_code == 200 and r.json()["ungrouped"] == 1
    assert client.get("/api/papers/openalex:W1").json()["tag"] == ""
    assert client.delete("/api/tags/不存在").status_code == 404


def test_paper_tag_assign_clear_and_batch(monkeypatch, tmp_path):
    _seed(tmp_path).close()
    client = _client(monkeypatch, tmp_path)

    # 单篇归类（自动建组）与清除
    r = client.patch("/api/papers/openalex:W1", json={"tag": "综述收集"})
    assert r.status_code == 200 and r.json()["tag"] == "综述收集"
    assert client.patch("/api/papers/openalex:W1", json={"tag": None}).json()["tag"] == ""
    assert client.patch("/api/papers/openalex:NOPE", json={"tag": "x"}).status_code == 404

    # 批量归类：missing 原样返回
    r = client.post("/api/papers/batch-tag",
                    json={"source_ids": ["openalex:W1", "openalex:W2", "openalex:NOPE"],
                          "tag": "批量组"})
    assert r.status_code == 200
    assert r.json() == {"updated": 2, "missing": ["openalex:NOPE"], "tag": "批量组"}
    assert client.get("/api/papers/openalex:W2").json()["tag"] == "批量组"

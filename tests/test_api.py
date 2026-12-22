"""核心 Web API 回归测试（健康检查、论文列表/详情/上传/标签/删除、会话 CRUD）。"""

from __future__ import annotations

from fastapi.testclient import TestClient

from paper_agent.library import Library
from paper_agent.models import Paper
from paper_agent.server import deps
from paper_agent.server.app import create_app


def _paper(sid: str, title: str, *, doi=None) -> Paper:
    return Paper(
        source=sid.split(":", 1)[0],
        source_id=sid,
        title=title,
        doi=doi,
        pdf_urls=["http://x/a.pdf"],
        abstract="摘要内容",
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


def test_health_and_papers_list_filter(monkeypatch, tmp_path):
    _seed(tmp_path).close()
    client = _client(monkeypatch, tmp_path)
    assert client.get("/api/health").json()["ok"] is True

    r = client.get("/api/papers", params={"status": "parsed"})
    assert [p["source_id"] for p in r.json()["papers"]] == ["openalex:W1"]

    r = client.get("/api/papers", params={"q": "cooking"})
    assert [p["source_id"] for p in r.json()["papers"]] == ["openalex:W2"]
    assert r.json()["papers"][0]["abstract"] == ""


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


def test_paper_detail_tag_delete_and_upload(monkeypatch, tmp_path):
    _seed(tmp_path).close()
    client = _client(monkeypatch, tmp_path)

    assert client.get("/api/papers/openalex:NOPE").status_code == 404
    det = client.get("/api/papers/openalex:W1")
    assert det.status_code == 200
    assert det.json()["title"] == "Graph Neural Survey"
    assert det.json()["abstract"] == "摘要内容"

    # 更新单篇标签
    r = client.patch("/api/papers/openalex:W1", json={"tag": "综述收集"})
    assert r.status_code == 200 and r.json()["tag"] == "综述收集"
    assert client.patch("/api/papers/openalex:W1", json={"tag": None}).json()["tag"] == ""
    assert client.patch("/api/papers/openalex:NOPE", json={"tag": "x"}).status_code == 404

    # 删除论文
    monkeypatch.setattr(deps, "delete_paper", lambda sid, *, cfg, lib: lib.delete(sid))
    assert client.delete("/api/papers/openalex:W2").json()["ok"] is True
    assert client.delete("/api/papers/openalex:NOPE").status_code == 404

    # 上传本地 PDF
    def fake_import(path, *, cfg, lib, tag="本地上传"):
        paper = Paper(source="local", source_id="local:test-aabbccdd", title="My Local Paper")
        lib.upsert_paper(paper, tag=tag)
        lib.set_status("local:test-aabbccdd", "downloaded", pdf_path=str(path))
        return lib.get("local:test-aabbccdd"), True

    monkeypatch.setattr(deps, "import_local_file", fake_import)
    up = client.post(
        "/api/papers/upload",
        files={"file": ("my paper.pdf", b"%PDF-fake", "application/pdf")},
        data={"auto_index": "false"},
    )
    assert up.status_code == 201
    assert up.json()["is_new"] is True
    assert up.json()["paper"]["source_id"] == "local:test-aabbccdd"


def test_sessions_crud(monkeypatch, tmp_path):
    _seed(tmp_path).close()
    client = _client(monkeypatch, tmp_path)

    created = client.post("/api/sessions", json={"title": "测试会话"})
    assert created.status_code == 201
    sid = created.json()["id"]

    sessions = client.get("/api/sessions").json()["sessions"]
    assert [s["id"] for s in sessions] == [sid]
    assert client.get(f"/api/sessions/{sid}/messages").json()["messages"] == []

    assert client.delete(f"/api/sessions/{sid}").status_code == 200
    assert client.get(f"/api/sessions/{sid}/messages").status_code == 404

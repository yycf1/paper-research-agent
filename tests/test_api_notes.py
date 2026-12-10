"""笔记 API 测试：CRUD、链接解析、反向链接、补全候选、参数校验。"""

from __future__ import annotations

from fastapi.testclient import TestClient

from paper_agent.library import Library
from paper_agent.models import Paper
from paper_agent.server import deps
from paper_agent.server.app import create_app


def _paper(sid: str, title: str) -> Paper:
    return Paper(source=sid.split(":", 1)[0], source_id=sid, title=title,
                 abstract="摘要", pdf_urls=["http://x/a.pdf"])


class _FakeStore:
    def __init__(self, path):
        pass

    def count(self):
        return 0


def _client(monkeypatch, tmp_path) -> TestClient:
    cfg = {"data_dir": str(tmp_path / "data"), "proxy": "", "sources": {}}
    monkeypatch.setattr(deps, "load_config", lambda: cfg)
    monkeypatch.setattr(deps, "VectorStore", _FakeStore)
    return TestClient(create_app())


def _seed(tmp_path) -> None:
    lib = Library(tmp_path / "data" / "library.db")
    lib.upsert_paper(_paper("arxiv:1706.03762", "Attention Is All You Need"))
    lib.upsert_paper(_paper("arxiv:1512.03385", "Deep Residual Learning"))
    lib.close()


def test_note_crud(monkeypatch, tmp_path):
    _seed(tmp_path)
    c = _client(monkeypatch, tmp_path)

    created = c.post("/api/notes", json={"title": "读 Transformer",
                                         "body": "自注意力没有递归",
                                         "paper_id": "arxiv:1706.03762"})
    assert created.status_code == 201, created.text
    nid = created.json()["note"]["id"]
    assert created.json()["note"]["paper_id"] == "arxiv:1706.03762"

    got = c.get(f"/api/notes/{nid}").json()["note"]
    assert got["title"] == "读 Transformer"
    assert got["links"] == []

    upd = c.put(f"/api/notes/{nid}", json={"title": "读 Transformer（二）",
                                           "body": "补充：位置编码见 [[paper:arxiv:1512.03385]]"})
    assert upd.status_code == 200
    note = upd.json()["note"]
    assert note["title"] == "读 Transformer（二）"
    assert [(l["kind"], l["id"]) for l in note["links"]] == [("paper", "arxiv:1512.03385")]
    assert note["links"][0]["title"] == "Deep Residual Learning"

    assert c.delete(f"/api/notes/{nid}").json() == {"ok": True}
    assert c.get(f"/api/notes/{nid}").status_code == 404


def test_notes_list_filter_and_search(monkeypatch, tmp_path):
    _seed(tmp_path)
    c = _client(monkeypatch, tmp_path)
    c.post("/api/notes", json={"title": "混合检索", "body": "BM25 与向量用 RRF 融合",
                               "paper_id": "arxiv:1706.03762"})
    c.post("/api/notes", json={"title": "独立想法", "body": "和论文无关"})

    all_notes = c.get("/api/notes").json()
    assert all_notes["total"] == 2
    by_paper = c.get("/api/notes", params={"paper_id": "arxiv:1706.03762"}).json()
    assert by_paper["total"] == 1
    assert by_paper["notes"][0]["title"] == "混合检索"
    searched = c.get("/api/notes", params={"q": "RRF"}).json()
    assert [n["title"] for n in searched["notes"]] == ["混合检索"]


def test_backlinks_and_candidates(monkeypatch, tmp_path):
    _seed(tmp_path)
    c = _client(monkeypatch, tmp_path)
    c.post("/api/notes", json={"title": "对比", "body": "见 [[paper:arxiv:1512.03385]]"})

    back = c.get("/api/notes/backlinks", params={"kind": "paper", "id": "arxiv:1512.03385"}).json()
    assert len(back["links"]) == 1
    assert back["links"][0]["note_title"] == "对比"
    assert back["links"][0]["missing"] is False

    cand = c.get("/api/notes/link-candidates", params={"q": "attention"}).json()
    assert cand["papers"][0]["id"] == "arxiv:1706.03762"
    # 当前论文即使搜不到也要排第一位：在详情页写笔记最常链的就是正在读的这篇
    cand2 = c.get("/api/notes/link-candidates",
                  params={"q": "完全不匹配", "paper_id": "arxiv:1706.03762"}).json()
    assert cand2["papers"][0]["id"] == "arxiv:1706.03762"


def test_note_validation(monkeypatch, tmp_path):
    _seed(tmp_path)
    c = _client(monkeypatch, tmp_path)

    assert c.post("/api/notes", json={"title": "  ", "body": "x"}).status_code == 400
    assert c.post("/api/notes", json={"title": "x", "paper_id": "arxiv:不存在"}).status_code == 400
    assert c.post("/api/notes", json={"title": "x" * 200}).status_code == 422
    nid = c.post("/api/notes", json={"title": "ok"}).json()["note"]["id"]
    assert c.put(f"/api/notes/{nid}", json={"title": ""}).status_code == 400
    assert c.put("/api/notes/不存在", json={"title": "x"}).status_code == 404
    assert c.delete("/api/notes/不存在").status_code == 404

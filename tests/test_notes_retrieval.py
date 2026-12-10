"""笔记进检索：作为第三路召回参与 RRF 融合，并按范围过滤、可开关关闭。"""

from __future__ import annotations

from paper_agent.library import Library
from paper_agent.models import Paper
from paper_agent.notes import NoteStore
from paper_agent.rag.qa import Retriever, build_context, sources_from_hits
from paper_agent.rag.vectorstore import Hit


def hit(cid, text, paper="p1"):
    return Hit(paper, "测试论文", "方法", 1, text, .3, chunk_id=cid)


class Store:
    """只提供论文块；笔记走 NoteStore，两者在 fuse 处汇合。"""

    def __init__(self, chunks):
        self._chunks = chunks

    def all_hits(self, *, paper_id=None, paper_ids=None):
        return [h for h in self._chunks
                if paper_id is None and paper_ids is None or h.paper_id in (paper_ids or [paper_id])]

    def query(self, vector, *, k, paper_id=None, paper_ids=None):
        return self.all_hits(paper_id=paper_id, paper_ids=paper_ids)


def _cfg(tmp_path, **notes_cfg) -> dict:
    return {
        "data_dir": str(tmp_path / "data"),
        "retrieval": {"hybrid": True, "candidate_k": 20},
        "notes": notes_cfg or {"in_retrieval": True},
    }


def _seed(tmp_path) -> None:
    lib = Library(tmp_path / "data" / "library.db")
    lib.upsert_paper(Paper(source="arxiv", source_id="arxiv:1", title="Graph Survey"))
    lib.upsert_paper(Paper(source="arxiv", source_id="arxiv:2", title="Cooking 101"))
    lib.close()
    notes = NoteStore(tmp_path / "data" / "library.db")
    notes.create("消息传递的理解", "图神经网络靠消息传递聚合邻居特征", paper_id="arxiv:1")
    notes.create("无关的念头", "今晚吃什么", paper_id="arxiv:2")
    notes.close()


def test_note_hit_joins_fusion(tmp_path):
    _seed(tmp_path)
    r = Retriever(Store([hit("a", "graph attention 图神经网络")]),
                  embed_fn=lambda _: [[1., 0.]], cfg=_cfg(tmp_path))
    hits = r.retrieve("图神经网络 消息传递")
    note_hits = [h for h in hits if h.chunk_id.startswith("note:")]
    assert len(note_hits) == 1
    assert note_hits[0].mode == "note"
    assert note_hits[0].title == "消息传递的理解"
    assert note_hits[0].paper_id.startswith("note:")

    # 上下文与出处要把笔记和论文区分开
    ctx = build_context(hits)
    assert "我的笔记《消息传递的理解》" in ctx
    kinds = {s["kind"] for s in sources_from_hits(hits)}
    assert kinds == {"paper", "note"}


def test_scope_limits_notes_to_selected_papers(tmp_path):
    _seed(tmp_path)
    store = Store([hit("a", "graph")])
    r = Retriever(store, embed_fn=lambda _: [[1., 0.]], cfg=_cfg(tmp_path))
    # 只选 arxiv:2 → 只应召回挂在它下面的「无关的念头」
    hits = r.retrieve("吃什么 图", paper_id="arxiv:2")
    assert [h.title for h in hits if h.chunk_id.startswith("note:")] == ["无关的念头"]

    # 全库范围 → 两条笔记都参与
    all_hits = Retriever(store, embed_fn=lambda _: [[1., 0.]],
                         cfg=_cfg(tmp_path)).retrieve("图 吃什么 消息传递")
    assert len([h for h in all_hits if h.chunk_id.startswith("note:")]) == 2


def test_notes_can_be_switched_off(tmp_path):
    _seed(tmp_path)
    r = Retriever(Store([hit("a", "graph attention 图神经网络")]),
                  embed_fn=lambda _: [[1., 0.]],
                  cfg=_cfg(tmp_path, in_retrieval=False))
    hits = r.retrieve("图神经网络 消息传递")
    assert all(not h.chunk_id.startswith("note:") for h in hits)


def test_no_notes_table_is_harmless(tmp_path):
    """没有 notes 表（老库未迁移）时，检索照常工作。"""
    lib = Library(tmp_path / "data" / "library.db")
    lib.upsert_paper(Paper(source="arxiv", source_id="arxiv:1", title="Graph Survey"))
    lib.close()
    r = Retriever(Store([hit("a", "graph")]), embed_fn=lambda _: [[1., 0.]], cfg=_cfg(tmp_path))
    assert [h.chunk_id for h in r.retrieve("graph")] == ["a"]

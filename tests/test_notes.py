"""NoteStore（个人笔记）测试：CRUD、[[...]] 链接解析、反向链接、删除后的链接残留。"""

from __future__ import annotations

import pytest

from paper_agent.library import Library
from paper_agent.models import Paper
from paper_agent.notes import NoteStore


@pytest.fixture
def store(tmp_path):
    db = tmp_path / "library.db"
    # papers 表由 Library 建；NoteStore 只负责笔记与链接两张表
    lib = Library(db)
    lib.upsert_paper(Paper(source="arxiv", source_id="arxiv:1706.03762",
                           title="Attention Is All You Need"))
    lib.upsert_paper(Paper(source="arxiv", source_id="arxiv:1512.03385",
                           title="Deep Residual Learning for Image Recognition"))
    lib.close()
    notes = NoteStore(db)
    try:
        yield notes
    finally:
        notes.close()


def test_note_crud(store):
    n = store.create("读 DGRec", "baseline 用了 LightGCN", paper_id="arxiv:1706.03762")
    assert n.title == "读 DGRec"
    assert store.get(n.id).body == "baseline 用了 LightGCN"

    store.update(n.id, "读 DGRec（第二遍）", "补充：数据划分有泄漏")
    got = store.get(n.id)
    assert got.title == "读 DGRec（第二遍）"
    assert got.updated_at >= n.updated_at

    # 按论文过滤
    assert [x.id for x in store.list(paper_id="arxiv:1706.03762")] == [n.id]
    assert store.list(paper_id="arxiv:1512.03385") == []
    # 全部（含独立笔记）
    store.create("独立笔记", "没有挂论文")
    assert len(store.list()) == 2

    store.delete(n.id)
    assert store.get(n.id) is None
    assert len(store.list()) == 1


def test_exact_link_and_backlink(store):
    n = store.create("对比", "见 [[paper:arxiv:1512.03385]]")
    out = store.links_of(n.id)
    assert len(out) == 1
    assert (out[0].to_kind, out[0].to_id) == ("paper", "arxiv:1512.03385")
    assert out[0].to_title == "Deep Residual Learning for Image Recognition"

    back = store.backlinks("paper", "arxiv:1512.03385")
    assert len(back) == 1
    assert back[0].from_note == n.id
    assert back[0].from_title == "对比"
    assert back[0].direction == "in"


def test_title_link_resolves_to_paper(store):
    """手写 [[标题]] 也要能解析：大小写与标点差异不应影响匹配。"""
    n = store.create("手写", "参考 [[ATTENTION IS ALL YOU NEED]] 的做法")
    out = store.links_of(n.id)
    assert [(l.to_kind, l.to_id) for l in out] == [("paper", "arxiv:1706.03762")]
    assert len(store.backlinks("paper", "arxiv:1706.03762")) == 1


def test_note_to_note_link(store):
    a = store.create("RAG 检索优化", "混合检索 + rerank")
    b = store.create("向量库选型", "参照 [[note:%s]] 的结论" % a.id)
    assert [(l.to_kind, l.to_id) for l in store.links_of(b.id)] == [("note", a.id)]
    back = store.backlinks("note", a.id)
    assert [l.from_note for l in back] == [b.id]


def test_unmatched_link_is_ignored(store):
    """写了个不存在的标题：不当链，但也不能报错。"""
    n = store.create("乱写", "参见 [[不存在的论文]]")
    assert store.links_of(n.id) == []


def test_link_diff_add_and_remove(store):
    n = store.create("会改", "先链 [[paper:arxiv:1706.03762]]")
    assert len(store.links_of(n.id)) == 1
    # 去掉标记 → 链接要真的移除
    store.update(n.id, "会改", "改成不链了")
    assert store.links_of(n.id) == []
    assert store.backlinks("paper", "arxiv:1706.03762") == []
    # 再加回来
    store.update(n.id, "会改", "又链 [[paper:arxiv:1706.03762]]")
    assert len(store.links_of(n.id)) == 1


def test_delete_note_cleans_outgoing_links(store):
    a = store.create("A", "链到 [[paper:arxiv:1512.03385]]")
    store.delete(a.id)
    assert store.backlinks("paper", "arxiv:1512.03385") == []
    assert store.links_of(a.id) == []


def test_backlink_survives_target_deletion(store):
    """论文被删后，反向链接仍保留它曾叫什么，并标记为已删除。"""
    from pathlib import Path

    n = store.create("引用", "见 [[paper:arxiv:1706.03762]]")
    db_file = Path(store.conn.execute("PRAGMA database_list").fetchone()["file"])
    lib = Library(db_file)
    lib.delete("arxiv:1706.03762")
    lib.close()
    back = store.backlinks("paper", "arxiv:1706.03762")
    assert len(back) == 1
    assert back[0].to_title == "Attention Is All You Need"  # 历史标题保留
    assert back[0].to_missing is True


def test_search(store):
    store.create("混合检索笔记", "BM25 与向量融合用 RRF")
    store.create("别的", "无关内容")
    hit = store.search("bm25")
    assert len(hit) == 1
    assert "混合检索" in hit[0].title
    assert store.search("RRF")[0].title == "混合检索笔记"
    assert store.search("完全不存在的词") == []


def test_unclosed_bracket_does_not_swallow_real_link(store):
    """正文里有个没闭合的 [[，不能把后面真正的链接一起吞掉。"""
    n = store.create("边界情况", "开头 [[ 没闭合，后面 [[paper:arxiv:1512.03385]] 才是真链接")
    out = store.links_of(n.id)
    assert [(l.to_kind, l.to_id) for l in out] == [("paper", "arxiv:1512.03385")]


def test_unclosed_bracket_does_not_swallow_real_link(store):
    """正文里有个没闭合的 [[，不能把后面真正的链接一起吞掉。"""
    n = store.create("边界情况", "开头 [[ 没闭合，后面 [[paper:arxiv:1512.03385]] 才是真链接")
    out = store.links_of(n.id)
    assert [(l.to_kind, l.to_id) for l in out] == [("paper", "arxiv:1512.03385")]

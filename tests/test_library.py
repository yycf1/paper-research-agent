"""library.db 账本测试：状态机、两级去重、元数据合并不改状态。"""

from pathlib import Path

from paper_agent.library import Library
from paper_agent.models import Paper


def make_paper(sid: str, title: str, **kw) -> Paper:
    defaults = dict(source="openalex", title=title)
    return Paper(source_id=sid, **{**defaults, **kw})


def make_lib(tmp_path: Path) -> Library:
    return Library(tmp_path / "test.db")


def test_upsert_new_and_status_flow(tmp_path):
    lib = make_lib(tmp_path)
    p = make_paper("openalex:W1", "Deep Learning")
    assert lib.upsert_paper(p) is True
    assert lib.get("openalex:W1").status == "discovered"

    lib.set_status("openalex:W1", "downloaded", pdf_path="data/papers/x/paper.pdf")
    rec = lib.get("openalex:W1")
    assert rec.status == "downloaded"
    assert rec.pdf_path.endswith("paper.pdf")

    # 重试成功清除 error
    lib.set_status("openalex:W1", "download_failed", error="HTTP 403")
    assert lib.get("openalex:W1").error == "HTTP 403"
    lib.set_status("openalex:W1", "downloaded", error=None, pdf_path="p.pdf")
    assert lib.get("openalex:W1").error is None


def test_find_duplicate_by_doi_and_fuzzy_title(tmp_path):
    lib = make_lib(tmp_path)
    lib.upsert_paper(make_paper("openalex:W1", "Attention Is All You Need!", doi="10.1/abc"))

    # DOI 命中（即使标题写法不同）
    dup = lib.find_duplicate(make_paper("arxiv:1", "完全不同的标题", doi="10.1/abc"))
    assert dup == "openalex:W1"

    # 模糊标题命中（大小写/标点变体，无 DOI）
    dup = lib.find_duplicate(make_paper("europepmc:PMC1", "attention   is all you need"))
    assert dup == "openalex:W1"

    # 无重复
    assert lib.find_duplicate(make_paper("arxiv:2", "Unrelated Work")) is None


def test_upsert_existing_merges_metadata_but_keeps_status(tmp_path):
    lib = make_lib(tmp_path)
    lib.upsert_paper(make_paper("openalex:W1", "Paper A", doi="10.1/a"))
    lib.set_status("openalex:W1", "downloaded", pdf_path="p.pdf")

    # 另一源补充了 pdf 链接与摘要（不同 source_id，标题相同 → 合并到新条目）
    # 同一 source_id 再次 upsert：补空字段但状态/路径保留
    lib.upsert_paper(
        make_paper("openalex:W1", "Paper A", doi="10.1/a", abstract="新增摘要",
                   pdf_urls=["http://x/1.pdf"])
    )
    rec = lib.get("openalex:W1")
    assert rec.status == "downloaded"
    assert rec.pdf_path == "p.pdf"
    assert rec.paper.abstract == "新增摘要"
    assert rec.paper.pdf_urls == ["http://x/1.pdf"]
    assert not rec.paper.abstract_only


def test_list_filter_and_counts(tmp_path):
    lib = make_lib(tmp_path)
    lib.upsert_paper(make_paper("openalex:W1", "A"))
    lib.upsert_paper(make_paper("openalex:W2", "B"))
    lib.upsert_paper(make_paper("openalex:W3", "C"))
    lib.set_status("openalex:W2", "downloaded")
    assert lib.counts() == {"discovered": 2, "downloaded": 1}
    assert len(lib.list(status="discovered")) == 2
    assert len(lib.list()) == 3


def test_find_fragment(tmp_path):
    lib = make_lib(tmp_path)
    lib.upsert_paper(make_paper("openalex:W2741809807", "A"))
    assert lib.find("W2741809807") == ["openalex:W2741809807"]
    assert lib.find("不存在") == []


# ---------------------------------------------------------------------------
# 分组管理（M13）：主动建组、归类、重命名、删除
# ---------------------------------------------------------------------------


def test_create_group_and_groups_listing(tmp_path):
    lib = make_lib(tmp_path)
    assert lib.create_group("知识图谱调研") is True
    assert lib.create_group("知识图谱调研") is False  # 幂等
    # 空分组也在列，计数为 0
    assert lib.groups() == [{"name": "知识图谱调研", "count": 0}]
    try:
        lib.create_group("   ")
        raise AssertionError("空名应当抛 ValueError")
    except ValueError:
        pass


def test_seed_groups_from_existing_paper_tags(tmp_path):
    """老库升级：已有论文标签自动登记进 groups 表（迁移幂等）。"""
    lib = make_lib(tmp_path)
    lib.upsert_paper(make_paper("openalex:W1", "A"), tag="检索主题X")
    lib.upsert_paper(make_paper("openalex:W2", "B"), tag="检索主题X")
    lib.upsert_paper(make_paper("openalex:W3", "C"), tag="本地上传")
    groups = {g["name"]: g["count"] for g in lib.groups()}
    assert groups == {"检索主题X": 2, "本地上传": 1}


def test_set_tag_assign_and_clear(tmp_path):
    lib = make_lib(tmp_path)
    lib.upsert_paper(make_paper("openalex:W1", "A"))
    lib.set_tag("openalex:W1", "综述")
    assert lib.get("openalex:W1").tag == "综述"
    # 归类时自动登记分组
    assert [g["name"] for g in lib.groups()] == ["综述"]
    lib.set_tag("openalex:W1", None)
    assert lib.get("openalex:W1").tag == ""
    # 空分组保留（主动创建的组不因移出而消失）
    assert [g["name"] for g in lib.groups()] == ["综述"]
    try:
        lib.set_tag("openalex:NOPE", "x")
        raise AssertionError("不存在的论文应当抛 ValueError")
    except ValueError:
        pass


def test_rename_group_updates_papers(tmp_path):
    lib = make_lib(tmp_path)
    lib.upsert_paper(make_paper("openalex:W1", "A"), tag="旧名")
    lib.upsert_paper(make_paper("openalex:W2", "B"), tag="旧名")
    moved = lib.rename_group("旧名", "新名")
    assert moved == 2
    assert lib.get("openalex:W1").tag == "新名"
    assert lib.get("openalex:W2").tag == "新名"
    assert [g["name"] for g in lib.groups()] == ["新名"]
    try:
        lib.rename_group("不存在", "x")
        raise AssertionError("应当抛 ValueError")
    except ValueError:
        pass
    lib.create_group("占用")
    try:
        lib.rename_group("新名", "占用")
        raise AssertionError("目标已存在应当抛 ValueError")
    except ValueError:
        pass


def test_delete_group_keeps_papers(tmp_path):
    lib = make_lib(tmp_path)
    lib.upsert_paper(make_paper("openalex:W1", "A"), tag="临时组")
    assert lib.delete_group("临时组") == 1
    assert lib.get("openalex:W1") is not None  # 论文保留
    assert lib.get("openalex:W1").tag == ""  # 回到未分组
    assert lib.groups() == []
    assert lib.delete_group("不存在") == 0


def test_set_tag_many_batch(tmp_path):
    lib = make_lib(tmp_path)
    lib.upsert_paper(make_paper("openalex:W1", "A"))
    lib.upsert_paper(make_paper("openalex:W2", "B"))
    out = lib.set_tag_many(["openalex:W1", "openalex:W2", "openalex:NOPE"], "批量组")
    assert out == {"updated": 2, "missing": ["openalex:NOPE"]}
    assert lib.get("openalex:W2").tag == "批量组"
    out = lib.set_tag_many(["openalex:W1", "openalex:W2"], None)
    assert out["updated"] == 2
    assert lib.get("openalex:W1").tag == ""


def _legacy_schema_db(path: Path) -> None:
    """构造 M30 之前的老库：没有失败账三列。"""
    import sqlite3

    conn = sqlite3.connect(path)
    conn.executescript(
        """
        CREATE TABLE papers (
            source_id TEXT PRIMARY KEY, title TEXT NOT NULL, norm_title TEXT NOT NULL,
            authors TEXT NOT NULL DEFAULT '[]', abstract TEXT NOT NULL DEFAULT '',
            year INTEGER, doi TEXT, citations INTEGER, pdf_urls TEXT NOT NULL DEFAULT '[]',
            landing_page TEXT, source TEXT NOT NULL, abstract_only INTEGER NOT NULL DEFAULT 0,
            status TEXT NOT NULL DEFAULT 'discovered', pdf_path TEXT, error TEXT,
            tag TEXT NOT NULL DEFAULT '', added_at TEXT NOT NULL, updated_at TEXT NOT NULL
        );
        INSERT INTO papers (source_id, title, norm_title, source, status, added_at, updated_at)
        VALUES ('openalex:W1', 'Old', 'old', 'openalex', 'discovered', '2026-01-01', '2026-01-01');
        """
    )
    conn.commit()
    conn.close()


def test_migration_adds_download_counter_columns(tmp_path):
    db = tmp_path / "legacy.db"
    _legacy_schema_db(db)
    lib = Library(db)
    try:
        rec = lib.get("openalex:W1")
        assert rec.download_attempts == 0 and rec.error_code is None and rec.last_download_at is None
        lib.record_download_attempt("openalex:W1", ok=False, code="access_denied")
        rec = lib.get("openalex:W1")
        assert rec.download_attempts == 1 and rec.error_code == "access_denied"
        assert rec.last_download_at is not None
    finally:
        lib.close()


def test_record_download_attempt_counters(tmp_path):
    lib = make_lib(tmp_path)
    lib.upsert_paper(make_paper("openalex:W2", "Counting"))
    lib.record_download_attempt("openalex:W2", ok=False, code="network")
    lib.record_download_attempt("openalex:W2", ok=False, code="network")
    assert lib.get("openalex:W2").download_attempts == 2
    lib.record_download_attempt("openalex:W2", ok=True)
    rec = lib.get("openalex:W2")
    assert rec.download_attempts == 0 and rec.error_code is None and rec.last_download_at is not None


def test_metadata_merge_preserves_failure_counters(tmp_path):
    lib = make_lib(tmp_path)
    lib.upsert_paper(make_paper("openalex:W3", "Merge", pdf_urls=["https://a/1.pdf"]))
    lib.record_download_attempt("openalex:W3", ok=False, code="access_denied")
    # 重新检索合并新链接：元数据更新不是一次下载尝试，失败账必须保留
    lib.upsert_paper(make_paper("openalex:W3", "Merge", pdf_urls=["https://a/1.pdf", "https://a/2.pdf"]))
    rec = lib.get("openalex:W3")
    assert rec.download_attempts == 1 and rec.error_code == "access_denied"

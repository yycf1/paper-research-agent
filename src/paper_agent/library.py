"""library.db：文献库账本（SQLite）。

全流程状态记录与跨源去重的唯一事实来源：
- 五态生命周期 discovered → downloaded → parsed → analyzed → indexed；
- DOI / 归一化标题两级去重；
- 所有命令与 LangGraph 节点围绕账本决定「跳过还是执行」（断点续跑、增量处理的基础）。
"""

from __future__ import annotations

import json
import sqlite3
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path

from paper_agent.models import Paper, merge_papers

_SCHEMA = """
CREATE TABLE IF NOT EXISTS papers (
    source_id     TEXT PRIMARY KEY,
    title         TEXT NOT NULL,
    norm_title    TEXT NOT NULL,
    authors       TEXT NOT NULL DEFAULT '[]',
    abstract      TEXT NOT NULL DEFAULT '',
    year          INTEGER,
    doi           TEXT,
    citations     INTEGER,
    pdf_urls      TEXT NOT NULL DEFAULT '[]',
    landing_page  TEXT,
    source        TEXT NOT NULL,
    abstract_only INTEGER NOT NULL DEFAULT 0,
    status        TEXT NOT NULL DEFAULT 'discovered',
    pdf_path      TEXT,
    error         TEXT,
    error_code    TEXT,
    download_attempts INTEGER NOT NULL DEFAULT 0,
    last_download_at  TEXT,
    tag           TEXT NOT NULL DEFAULT '',
    added_at      TEXT NOT NULL,
    updated_at    TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_papers_status ON papers(status);
CREATE INDEX IF NOT EXISTS idx_papers_norm_title ON papers(norm_title);
CREATE INDEX IF NOT EXISTS idx_papers_doi ON papers(doi);
CREATE TABLE IF NOT EXISTS groups (
    name       TEXT PRIMARY KEY,
    created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS reading_state (
    paper_id TEXT NOT NULL,
    owner TEXT NOT NULL,
    state TEXT NOT NULL,
    PRIMARY KEY (paper_id, owner)
);
CREATE TRIGGER IF NOT EXISTS reading_state_cleanup AFTER DELETE ON papers
BEGIN
    DELETE FROM reading_state WHERE paper_id = OLD.source_id;
END;
CREATE TABLE IF NOT EXISTS pending_deletions (
    source_id TEXT PRIMARY KEY,
    error TEXT NOT NULL DEFAULT '',
    updated_at TEXT NOT NULL
);
"""


@dataclass
class PaperRecord:
    """账本里的一行：Paper 元数据 + 流程状态 + 分组标签。"""

    paper: Paper
    status: str
    pdf_path: str | None
    error: str | None
    added_at: str
    tag: str = ""
    error_code: str | None = None      # 最近一次下载失败的分类（DownloadError.code）
    download_attempts: int = 0         # 连续自动下载失败次数；成功或手动补充后清零
    last_download_at: str | None = None


class Library:
    """papers 表的读写入口。命令完成后 commit，保证跨命令可见。"""

    def __init__(self, db_path: Path):
        self.db_path = db_path
        db_path.parent.mkdir(parents=True, exist_ok=True)
        # check_same_thread=False：Web 服务下依赖的创建与关闭可能落在不同的
        # 线程池工作线程（anyio 不保证线程亲和）；连接本身不跨线程共享
        self.conn = sqlite3.connect(db_path, check_same_thread=False)
        self.conn.row_factory = sqlite3.Row
        self.conn.executescript(_SCHEMA)
        self._migrate()

    def _migrate(self) -> None:
        """老库原地升级：缺列补齐（tag M10；下载失败账 M31）。

        下载失败账（error_code/download_attempts/last_download_at）服务两件事：
        冷却退避（避免每轮批跑对死地址反复烧请求）与「需手动补充」判定。
        groups 表让「主动创建空分组」成为可能；幂等登记：INSERT OR IGNORE。
        """
        cols = {r[1] for r in self.conn.execute("PRAGMA table_info(papers)")}
        if "tag" not in cols:
            self.conn.execute("ALTER TABLE papers ADD COLUMN tag TEXT NOT NULL DEFAULT ''")
        if "error_code" not in cols:
            self.conn.execute("ALTER TABLE papers ADD COLUMN error_code TEXT")
        if "download_attempts" not in cols:
            self.conn.execute("ALTER TABLE papers ADD COLUMN download_attempts INTEGER NOT NULL DEFAULT 0")
        if "last_download_at" not in cols:
            self.conn.execute("ALTER TABLE papers ADD COLUMN last_download_at TEXT")
        self.conn.execute(
            "INSERT OR IGNORE INTO groups (name, created_at)"
            " SELECT DISTINCT tag, ? FROM papers WHERE tag != ''",
            (datetime.now(UTC).isoformat(timespec="seconds"),),
        )
        self.conn.commit()

    def close(self) -> None:
        self.conn.close()

    # ---- 写入 ----

    def upsert_paper(self, paper: Paper, *, tag: str | None = None, commit: bool = True) -> bool:
        """入库新论文（status=discovered）；已存在则补充空缺元数据但绝不改变其状态。

        tag 只在首次入库时写入（检索词/上传标记，M10 分组用），已有条目不覆盖。
        返回是否为新论文。补充元数据是幂等的：arXiv/EuropePMC 后到的新链接、
        新摘要会并入已有条目，而已 downloaded/parsed 的状态不受影响。
        """
        if self.conn.execute("SELECT 1 FROM pending_deletions WHERE source_id=?", (paper.source_id,)).fetchone():
            raise ValueError("该论文仍有待清理的删除产物；请在任务记录中重试清理后再入库")
        existing = self.conn.execute(
            "SELECT source_id FROM papers WHERE source_id = ?", (paper.source_id,)
        ).fetchone()
        if existing:
            old = self.get(paper.source_id)
            assert old is not None
            paper = merge_papers(old.paper, paper)
            status = old.status
            is_new = False
        else:
            status = "discovered"
            is_new = True
        now = datetime.now(UTC).isoformat(timespec="seconds")
        first_tag = (tag or "") if is_new else self._tag_of(paper.source_id)
        if is_new and first_tag:
            # 入库打标与主动归类（set_tag）一致：分组登记进 groups 表（幂等）
            self.conn.execute(
                "INSERT OR IGNORE INTO groups (name, created_at) VALUES (?, ?)", (first_tag, now)
            )
        # 元数据合并不是一次下载尝试：已有条目的失败账原样保留（与 pdf_path 同理）
        counters = self._download_counters_of(paper.source_id) if not is_new else (None, 0, None)
        self.conn.execute(
            "INSERT OR REPLACE INTO papers (source_id, title, norm_title, authors, abstract,"
            " year, doi, citations, pdf_urls, landing_page, source, abstract_only,"
            " status, pdf_path, error, error_code, download_attempts, last_download_at,"
            " tag, added_at, updated_at)"
            " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                paper.source_id,
                paper.title,
                _norm_title(paper.title),
                json.dumps(paper.authors, ensure_ascii=False),
                paper.abstract,
                paper.year,
                paper.doi,
                paper.citations,
                json.dumps(paper.pdf_urls),
                paper.landing_page,
                paper.source,
                int(paper.abstract_only),
                status,
                self._pdf_path_of(paper.source_id) if not is_new else None,
                None,
                counters[0],
                counters[1],
                counters[2],
                first_tag,
                now if is_new else self._added_at_of(paper.source_id, now),
                now,
            ),
        )
        if commit:
            self.conn.commit()
        return is_new

    def set_status(
        self,
        source_id: str,
        status: str,
        *,
        error: str | None = None,
        pdf_path: str | None = None,
    ) -> None:
        """推进/标记状态；error 传 None 表示清除旧错误（重试成功时）。"""
        self.conn.execute(
            "UPDATE papers SET status = ?, error = ?,"
            " pdf_path = COALESCE(?, pdf_path), updated_at = ? WHERE source_id = ?",
            (status, error, pdf_path, datetime.now(UTC).isoformat(timespec="seconds"), source_id),
        )
        self.conn.commit()

    def record_download_attempt(self, source_id: str, *, ok: bool, code: str | None = None) -> None:
        """记一次自动下载尝试：成功清零失败账；失败计数 +1 并留原因代码。

        与 set_status 分开：下载成败（供冷却与「需手动补充」判定）和生命周期
        状态是两件事——no_link 失败回 discovered 但失败账照样累计。
        """
        now = datetime.now(UTC).isoformat(timespec="seconds")
        if ok:
            self.conn.execute(
                "UPDATE papers SET download_attempts = 0, error_code = NULL,"
                " last_download_at = ? WHERE source_id = ?",
                (now, source_id),
            )
        else:
            self.conn.execute(
                "UPDATE papers SET download_attempts = download_attempts + 1, error_code = ?,"
                " last_download_at = ? WHERE source_id = ?",
                (code, now, source_id),
            )
        self.conn.commit()

    def reset_download_counters(self, source_id: str) -> None:
        """手动补充全文后清失败账（区别于一次成功的自动下载：不计入 last_download_at）。"""
        self.conn.execute(
            "UPDATE papers SET download_attempts = 0, error_code = NULL WHERE source_id = ?",
            (source_id,),
        )
        self.conn.commit()

    # ---- 查询 ----

    def get(self, source_id: str) -> PaperRecord | None:
        row = self.conn.execute(
            "SELECT * FROM papers WHERE source_id = ?", (source_id,)
        ).fetchone()
        return _to_record(row) if row else None

    def list(self, status: str | None = None, *, tag: str | None = None) -> list[PaperRecord]:
        sql = "SELECT * FROM papers"
        conditions, params = [], []
        if status:
            conditions.append("status = ?")
            params.append(status)
        if tag:
            conditions.append("tag = ?")
            params.append(tag)
        if conditions:
            sql += " WHERE " + " AND ".join(conditions)
        sql += " ORDER BY added_at DESC"
        return [_to_record(r) for r in self.conn.execute(sql, params).fetchall()]

    def delete(self, source_id: str) -> bool:
        """删除一条账本记录（向量库与产物文件的清理由调用方负责）。"""
        cur = self.conn.execute("DELETE FROM papers WHERE source_id = ?", (source_id,))
        self.conn.commit()
        return cur.rowcount > 0

    def begin_delete(self, source_id: str) -> bool:
        with self.conn:
            if self.get(source_id) is None:
                return False
            self.conn.execute("INSERT OR REPLACE INTO pending_deletions VALUES (?, '', ?)",
                              (source_id, datetime.now(UTC).isoformat()))
            self.conn.execute("DELETE FROM papers WHERE source_id=?", (source_id,))
        return True

    def pending_deletions(self) -> list[dict]:
        return [dict(row) for row in self.conn.execute("SELECT * FROM pending_deletions")]

    def finish_delete(self, source_id: str, error: str = "") -> None:
        with self.conn:
            if error:
                self.conn.execute("UPDATE pending_deletions SET error=?, updated_at=? WHERE source_id=?",
                                  (error[:1000], datetime.now(UTC).isoformat(), source_id))
            else:
                self.conn.execute("DELETE FROM pending_deletions WHERE source_id=?", (source_id,))

    def tags(self) -> dict[str, int]:
        """分组标签 → 数量（不含空标签）。兼容保留；分组导航请用 groups()。"""
        rows = self.conn.execute(
            "SELECT tag, COUNT(*) AS n FROM papers WHERE tag != '' GROUP BY tag ORDER BY n DESC"
        ).fetchall()
        return {r["tag"]: r["n"] for r in rows}

    def groups(self) -> list[dict]:
        """全部分组（groups 表 ∪ 论文实际标签）→ [{name, count}]，含空分组，按数量降序。

        count 实时查询不冗余存储：删除论文后分组计数自动收缩（M10 教训延续）。
        """
        rows = self.conn.execute(
            "SELECT t.name AS name,"
            " (SELECT COUNT(*) FROM papers WHERE tag = t.name) AS n"
            " FROM (SELECT name AS name FROM groups"
            "       UNION SELECT DISTINCT tag FROM papers WHERE tag != '') AS t"
            " ORDER BY n DESC, name ASC"
        ).fetchall()
        return [{"name": r["name"], "count": r["n"]} for r in rows]

    def create_group(self, name: str) -> bool:
        """主动创建分组（允许空组）。已存在返回 False。"""
        name = name.strip()
        if not name:
            raise ValueError("分组名不能为空")
        if len(name) > 60:
            raise ValueError("分组名过长（≤60 字符）")
        cur = self.conn.execute(
            "INSERT OR IGNORE INTO groups (name, created_at) VALUES (?, ?)",
            (name, datetime.now(UTC).isoformat(timespec="seconds")),
        )
        self.conn.commit()
        return cur.rowcount > 0

    def rename_group(self, old: str, new: str) -> int:
        """重命名分组（groups 表与论文标签同步更新）。返回涉及论文数。

        原分组不存在或新名已存在时抛 ValueError。
        """
        old, new = old.strip(), new.strip()
        if not new:
            raise ValueError("新分组名不能为空")
        if len(new) > 60:
            raise ValueError("新分组名过长（≤60 字符）")
        if old == new:
            return 0
        if self.conn.execute("SELECT 1 FROM groups WHERE name = ?", (old,)).fetchone() is None:
            raise ValueError(f"分组不存在：{old}")
        if self.conn.execute("SELECT 1 FROM groups WHERE name = ?", (new,)).fetchone() is not None:
            raise ValueError(f"目标分组已存在：{new}")
        now = datetime.now(UTC).isoformat(timespec="seconds")
        n = self.conn.execute(
            "SELECT COUNT(*) AS n FROM papers WHERE tag = ?", (old,)
        ).fetchone()["n"]
        # 论文可能挂着不在 groups 表里的标签（理论不该有，防御性同步）
        self.conn.execute("DELETE FROM groups WHERE name = ?", (old,))
        self.conn.execute(
            "INSERT OR IGNORE INTO groups (name, created_at) VALUES (?, ?)", (new, now)
        )
        self.conn.execute(
            "UPDATE papers SET tag = ?, updated_at = ? WHERE tag = ?", (new, now, old)
        )
        self.conn.commit()
        return n

    def delete_group(self, name: str) -> int:
        """删除分组：groups 行移除、组内论文全部回到「未分组」。返回涉及论文数。"""
        name = name.strip()
        n = self.conn.execute(
            "SELECT COUNT(*) AS n FROM papers WHERE tag = ?", (name,)
        ).fetchone()["n"]
        cur = self.conn.execute("DELETE FROM groups WHERE name = ?", (name,))
        if cur.rowcount == 0 and n == 0:
            return 0
        self.conn.execute(
            "UPDATE papers SET tag = '', updated_at = ? WHERE tag = ?",
            (datetime.now(UTC).isoformat(timespec="seconds"), name),
        )
        self.conn.commit()
        return n

    def set_tag(self, source_id: str, tag: str | None) -> bool:
        """主动归类：设置/清除单篇论文分组（None 或空串清除）。论文不存在抛 ValueError。

        非空标签自动登记进 groups 表（与入库打标行为一致）。
        """
        rec = self.get(source_id)
        if rec is None:
            raise ValueError(f"未找到论文：{source_id}")
        new_tag = (tag or "").strip()
        if len(new_tag) > 60:
            raise ValueError("分组名过长（≤60 字符）")
        if new_tag:
            self.create_group(new_tag)
        self.conn.execute(
            "UPDATE papers SET tag = ?, updated_at = ? WHERE source_id = ?",
            (new_tag, datetime.now(UTC).isoformat(timespec="seconds"), source_id),
        )
        self.conn.commit()
        return True

    def set_tag_many(self, source_ids: list[str], tag: str | None) -> dict:
        """批量归类/移出。返回 {updated, missing}（missing 为不存在的 id 原样返回）。"""
        new_tag = (tag or "").strip()
        if len(new_tag) > 60:
            raise ValueError("分组名过长（≤60 字符）")
        if new_tag:
            self.create_group(new_tag)
        now = datetime.now(UTC).isoformat(timespec="seconds")
        updated, missing = 0, []
        for sid in source_ids:
            cur = self.conn.execute(
                "UPDATE papers SET tag = ?, updated_at = ? WHERE source_id = ?",
                (new_tag, now, sid),
            )
            if cur.rowcount > 0:
                updated += 1
            else:
                missing.append(sid)
        self.conn.commit()
        return {"updated": updated, "missing": missing}

    def find(self, fragment: str) -> list[str]:
        """按 source_id 片段模糊查找（CLI 允许用户只输入 W274... 或 2401.12345）。"""
        rows = self.conn.execute(
            "SELECT source_id FROM papers WHERE source_id LIKE ? ORDER BY source_id",
            (f"%{fragment}%",),
        ).fetchall()
        return [r["source_id"] for r in rows]

    def find_duplicate(self, paper: Paper) -> str | None:
        """两级去重：先 DOI（非空精确匹配），再归一化标题。返回已有条目的 source_id。"""
        if paper.doi:
            row = self.conn.execute(
                "SELECT source_id FROM papers WHERE doi = ?", (paper.doi,)
            ).fetchone()
            if row:
                return row["source_id"]
        row = self.conn.execute(
            "SELECT source_id FROM papers WHERE norm_title = ?", (_norm_title(paper.title),)
        ).fetchone()
        return row["source_id"] if row else None

    def counts(self) -> dict[str, int]:
        rows = self.conn.execute(
            "SELECT status, COUNT(*) AS n FROM papers GROUP BY status"
        ).fetchall()
        return {r["status"]: r["n"] for r in rows}

    def snapshot(self) -> dict:
        """账本全表快照：全部行（含状态/分组/路径）+ 排序后的 id 列表 + sha256。

        供 Agent 结果核验（verification.py）比较任务执行前后的库差异。
        摘要算法固定为「按 source_id 排序后的全序列化行」——迁移加列时若想
        保持可比性，应显式列名而不是 SELECT *（当前行为与历史实现一致）。
        """
        import hashlib

        rows = [tuple(row) for row in self.conn.execute("select * from papers order by source_id")]
        ids = [row[0] for row in self.conn.execute("select source_id from papers order by source_id")]
        digest = hashlib.sha256(json.dumps(rows, ensure_ascii=False).encode()).hexdigest()
        return {"ids": ids, "sha256": digest}

    # ---- 内部 ----

    def _pdf_path_of(self, source_id: str) -> str | None:
        row = self.conn.execute(
            "SELECT pdf_path FROM papers WHERE source_id = ?", (source_id,)
        ).fetchone()
        return row["pdf_path"] if row else None

    def _tag_of(self, source_id: str) -> str:
        row = self.conn.execute(
            "SELECT tag FROM papers WHERE source_id = ?", (source_id,)
        ).fetchone()
        return (row["tag"] if row else "") or ""

    def _added_at_of(self, source_id: str, fallback: str) -> str:
        row = self.conn.execute(
            "SELECT added_at FROM papers WHERE source_id = ?", (source_id,)
        ).fetchone()
        return (row["added_at"] if row else None) or fallback

    def _download_counters_of(self, source_id: str) -> tuple[str | None, int, str | None]:
        row = self.conn.execute(
            "SELECT error_code, download_attempts, last_download_at FROM papers WHERE source_id = ?",
            (source_id,),
        ).fetchone()
        if row is None:
            return (None, 0, None)
        return (row["error_code"], row["download_attempts"] or 0, row["last_download_at"])


def _norm_title(title: str) -> str:
    from paper_agent.models import normalize_title

    return normalize_title(title)


def visible_paper_ids(db_path: Path, requested: list[str] | None = None) -> list[str] | None:
    """排除删除墓碑（pending_deletions）后的可见论文 id；没有墓碑时返回 None。

    检索层（rag）在召回前排掉已删除论文时使用：requested 给出则在其内过滤，
    为 None 时以账本全部论文为基准。只读 URI 打开，文件/表缺失或老库无该表
    都视为无墓碑（返回 None）——读取失败绝不阻塞正常检索。
    """
    if not db_path.is_file():
        return None
    import sqlite3

    try:
        with sqlite3.connect(db_path.resolve().as_uri() + "?mode=ro", uri=True) as conn:
            tables = {row[0] for row in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
            if "pending_deletions" not in tables:
                return None
            pending = {row[0] for row in conn.execute("SELECT source_id FROM pending_deletions")}
            if not pending:
                return None
            if requested is None:
                requested = [row[0] for row in conn.execute("SELECT source_id FROM papers")]
            return [sid for sid in requested if sid not in pending]
    except sqlite3.Error:
        return None


def _to_record(row: sqlite3.Row) -> PaperRecord:
    pdf_urls = json.loads(row["pdf_urls"])
    paper = Paper(
        source=row["source"],
        source_id=row["source_id"],
        title=row["title"],
        authors=json.loads(row["authors"]),
        abstract=row["abstract"],
        year=row["year"],
        doi=row["doi"],
        citations=row["citations"],
        pdf_urls=pdf_urls,
        landing_page=row["landing_page"],
        abstract_only=bool(row["abstract_only"]),
    )
    keys = row.keys()
    return PaperRecord(
        paper=paper,
        status=row["status"],
        pdf_path=row["pdf_path"],
        error=row["error"],
        added_at=row["added_at"],
        tag=row["tag"] if "tag" in keys else "",
        error_code=row["error_code"] if "error_code" in keys else None,
        download_attempts=row["download_attempts"] if "download_attempts" in keys else 0,
        last_download_at=row["last_download_at"] if "last_download_at" in keys else None,
    )

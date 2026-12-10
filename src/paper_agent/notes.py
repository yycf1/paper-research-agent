"""个人笔记存储：notes 与 note_links 两张表，与文献库账本同库（library.db）。

设计要点：
- 笔记是「第二类知识」。论文是外部输入，笔记是用户自己的理解，两者共同构成知识库；
  因此笔记要能独立存在（paper_id 为空），也能挂在某篇论文下。
- 双向链接用 `[[paper:source_id]]` / `[[note:id]]` 精确形式，也接受 `[[标题]]`
  手写形式（按归一化标题匹配论文，再匹配笔记）。解析结果落在 note_links 表，
  反向链接一次索引查询就能拿到。
- to_title 冗余存标题：被链的论文或笔记被删后，反向链接仍能显示「曾引用《XXX》（已删除）」，
  不会变成一串无意义的 id。
- 与 Library / ChatStore 相同的连接模式：每次请求自己开、用完即关。
"""

from __future__ import annotations

import re
import sqlite3
import uuid
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path

from paper_agent.models import normalize_title

_SCHEMA = """
CREATE TABLE IF NOT EXISTS notes (
    id         TEXT PRIMARY KEY,
    title      TEXT NOT NULL,
    body       TEXT NOT NULL DEFAULT '',
    paper_id   TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_notes_paper ON notes(paper_id);
CREATE TABLE IF NOT EXISTS note_links (
    from_note TEXT NOT NULL,
    to_kind   TEXT NOT NULL,
    to_id     TEXT NOT NULL,
    to_title  TEXT NOT NULL DEFAULT '',
    PRIMARY KEY (from_note, to_kind, to_id)
);
CREATE INDEX IF NOT EXISTS idx_note_links_target ON note_links(to_kind, to_id);
"""

# [[paper:openalex:W123]] / [[note:ab12cd]] 精确形式，或 [[任意标题]] 手写形式。
# 精确形式里允许再含冒号（source_id 自带命名空间），所以 kind 后到右括号前全部吃掉。
_EXACT_RE = re.compile(r"\[\[(paper|note):([^\[\]]+)\]\]")
_ANY_RE = re.compile(r"\[\[([^\[\]]+)\]\]")


def _now() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds")


@dataclass
class Note:
    id: str
    title: str
    body: str
    paper_id: str | None
    created_at: str
    updated_at: str


@dataclass
class NoteLink:
    """一条链接。direction: out=该笔记指向别人，in=别人指向该笔记。

    to_title 是解析时冗余存下的历史标题：目标被删后它仍保留原值，前端配合
    to_missing 显示「《原题》（已删除）」，而不是变成一串无意义的 id。
    """

    from_note: str
    from_title: str
    to_kind: str
    to_id: str
    to_title: str
    direction: str
    to_missing: bool = False


class NoteStore:
    """notes / note_links 的读写入口。"""

    def __init__(self, db_path: Path):
        db_path.parent.mkdir(parents=True, exist_ok=True)
        self.conn = sqlite3.connect(db_path, check_same_thread=False)
        self.conn.row_factory = sqlite3.Row
        self.conn.executescript(_SCHEMA)
        self.conn.commit()

    def close(self) -> None:
        self.conn.close()

    # ---- 读写 ----

    def create(self, title: str, body: str = "", paper_id: str | None = None) -> Note:
        nid = uuid.uuid4().hex[:12]
        now = _now()
        self.conn.execute(
            "INSERT INTO notes (id, title, body, paper_id, created_at, updated_at)"
            " VALUES (?, ?, ?, ?, ?, ?)",
            (nid, title, body, paper_id, now, now),
        )
        self._reindex_links(nid, body)
        self.conn.commit()
        return Note(nid, title, body, paper_id, now, now)

    def update(self, nid: str, title: str, body: str) -> Note:
        row = self.conn.execute("SELECT * FROM notes WHERE id = ?", (nid,)).fetchone()
        if not row:
            raise KeyError(f"笔记不存在：{nid}")
        self.conn.execute(
            "UPDATE notes SET title = ?, body = ?, updated_at = ? WHERE id = ?",
            (title, body, _now(), nid),
        )
        self._reindex_links(nid, body)
        self.conn.commit()
        return self.get(nid)

    def delete(self, nid: str) -> None:
        # 先删指向外部的链接，再删笔记：否则 note_links 里残留的 from_note
        # 会让反向链接查询返回一条打不开的记录。
        self.conn.execute("DELETE FROM note_links WHERE from_note = ?", (nid,))
        self.conn.execute("DELETE FROM notes WHERE id = ?", (nid,))
        self.conn.commit()

    def get(self, nid: str) -> Note | None:
        row = self.conn.execute("SELECT * FROM notes WHERE id = ?", (nid,)).fetchone()
        return self._to_note(row) if row else None

    def list(self, paper_id: str | None = None, limit: int = 200) -> list[Note]:
        """按论文过滤；paper_id=None 返回全部（含独立笔记）。"""
        if paper_id is None:
            rows = self.conn.execute(
                "SELECT * FROM notes ORDER BY updated_at DESC LIMIT ?", (limit,)
            ).fetchall()
        else:
            rows = self.conn.execute(
                "SELECT * FROM notes WHERE paper_id = ? ORDER BY updated_at DESC LIMIT ?",
                (paper_id, limit),
            ).fetchall()
        return [self._to_note(r) for r in rows]

    def search(self, query: str, limit: int = 20) -> list[Note]:
        """标题/正文包含匹配（大小写不敏感）。检索主路走 RAG，这里供候选提示用。"""
        like = f"%{query.strip()}%"
        rows = self.conn.execute(
            "SELECT * FROM notes WHERE title LIKE ? OR body LIKE ?"
            " ORDER BY updated_at DESC LIMIT ?",
            (like, like, limit),
        ).fetchall()
        return [self._to_note(r) for r in rows]

    def search_papers(
        self, query: str, limit: int = 8, prefer_paper_id: str | None = None
    ) -> list[tuple[str, str, str]]:
        """按标题搜论文，返回 [(source_id, title, status)]，供 [[ 补全候选。

        prefer_paper_id：当前正在看的论文，搜不到时也放到第一位——在详情页里写笔记
        最常链接的就是正在读的这篇自己。
        """
        q = query.strip()
        if q:
            like = f"%{q}%"
            rows = self.conn.execute(
                "SELECT source_id, title, status FROM papers WHERE title LIKE ?"
                " ORDER BY added_at DESC LIMIT ?",
                (like, limit),
            ).fetchall()
        else:
            rows = self.conn.execute(
                "SELECT source_id, title, status FROM papers ORDER BY added_at DESC LIMIT ?",
                (limit,),
            ).fetchall()
        out = [(r["source_id"], r["title"], r["status"]) for r in rows]
        if prefer_paper_id and all(sid != prefer_paper_id for sid, _, _ in out):
            row = self.conn.execute(
                "SELECT source_id, title, status FROM papers WHERE source_id = ?",
                (prefer_paper_id,),
            ).fetchone()
            if row:
                out.insert(0, (row["source_id"], row["title"], row["status"]))
        return out[:limit]

    # ---- 链接 ----

    def links_of(self, nid: str) -> list[NoteLink]:
        """这条笔记指向哪些对象。"""
        rows = self.conn.execute(
            "SELECT l.*, n.title AS from_title FROM note_links l"
            " LEFT JOIN notes n ON n.id = l.from_note WHERE l.from_note = ?"
            " ORDER BY l.to_kind, l.to_title",
            (nid,),
        ).fetchall()
        return [self._to_link(r, "out") for r in rows]

    def backlinks(self, kind: str, target_id: str) -> list[NoteLink]:
        """哪些笔记指向这个对象（论文或笔记）。"""
        rows = self.conn.execute(
            "SELECT l.*, n.title AS from_title FROM note_links l"
            " LEFT JOIN notes n ON n.id = l.from_note"
            " WHERE l.to_kind = ? AND l.to_id = ? ORDER BY from_title",
            (kind, target_id),
        ).fetchall()
        return [self._to_link(r, "in") for r in rows]

    def _reindex_links(self, nid: str, body: str) -> None:
        """重解析正文里的 [[...]]，与库里已有链接取并集后做差量增删。

        并集而不是替换：`[[标题]]` 手写形式一旦解析成精确 id，用户随后改动标题
        不会让链接失效；反过来删掉正文里的链接标记则要真正移除链接。
        """
        old = {(r["to_kind"], r["to_id"]) for r in
               self.conn.execute("SELECT to_kind, to_id FROM note_links WHERE from_note = ?", (nid,))}
        new = {(k, i) for k, i, _ in self._resolve(body)}
        for kind, tid in old - new:
            self.conn.execute(
                "DELETE FROM note_links WHERE from_note = ? AND to_kind = ? AND to_id = ?",
                (nid, kind, tid),
            )
        for kind, tid in new - old:
            self.conn.execute(
                "INSERT OR REPLACE INTO note_links (from_note, to_kind, to_id, to_title)"
                " VALUES (?, ?, ?, ?)",
                (nid, kind, tid, self._title_of(kind, tid)),
            )

    def _resolve(self, body: str) -> list[tuple[str, str, str]]:
        """解析正文链接，返回 [(kind, id, title)]。未命中的手写形式跳过（不当链）。"""
        found: list[tuple[str, str, str]] = []
        seen: set[tuple[str, str]] = set()
        for m in _EXACT_RE.finditer(body):
            kind, raw = m.group(1), m.group(2).strip()
            if kind == "note":
                note = self.get(raw)
                if note and (kind, raw) not in seen:
                    seen.add((kind, raw))
                    found.append((kind, raw, note.title))
            else:
                title = self._paper_title(raw)
                if title is not None and (kind, raw) not in seen:
                    seen.add((kind, raw))
                    found.append((kind, raw, title))
        for m in _ANY_RE.finditer(body):
            token = m.group(1).strip()
            if not token or ":" in token:
                continue  # 精确形式已处理
            norm = normalize_title(token)
            paper_id = self._paper_id_by_norm(norm)
            if paper_id and ("paper", paper_id) not in seen:
                seen.add(("paper", paper_id))
                found.append(("paper", paper_id, self._paper_title(paper_id) or token))
                continue
            note = self._note_by_norm(norm)
            if note and ("note", note.id) not in seen:
                seen.add(("note", note.id))
                found.append(("note", note.id, note.title))
        return found

    def _paper_title(self, source_id: str) -> str | None:
        row = self.conn.execute(
            "SELECT title FROM papers WHERE source_id = ?", (source_id,)
        ).fetchone()
        return row["title"] if row else None

    def _paper_id_by_norm(self, norm: str) -> str | None:
        if not norm:
            return None
        row = self.conn.execute(
            "SELECT source_id FROM papers WHERE norm_title = ? LIMIT 1", (norm,)
        ).fetchone()
        return row["source_id"] if row else None

    def _note_by_norm(self, norm: str) -> Note | None:
        if not norm:
            return None
        for note in self.conn.execute("SELECT * FROM notes").fetchall():
            if normalize_title(note["title"]) == norm:
                return self._to_note(note)
        return None

    def _title_of(self, kind: str, target_id: str) -> str:
        if kind == "paper":
            return self._paper_title(target_id) or "（已删除的论文）"
        note = self.get(target_id)
        return note.title if note else "（已删除的笔记）"

    @staticmethod
    def _to_note(row: sqlite3.Row) -> Note:
        return Note(
            id=row["id"], title=row["title"], body=row["body"],
            paper_id=row["paper_id"], created_at=row["created_at"], updated_at=row["updated_at"],
        )

    def _to_link(self, row: sqlite3.Row, direction: str) -> NoteLink:
        if row["to_kind"] == "paper":
            alive = self.conn.execute(
                "SELECT 1 FROM papers WHERE source_id = ?", (row["to_id"],)
            ).fetchone()
        else:
            alive = self.conn.execute(
                "SELECT 1 FROM notes WHERE id = ?", (row["to_id"],)
            ).fetchone()
        return NoteLink(
            from_note=row["from_note"],
            from_title=row["from_title"] or "（来源笔记已删除）",
            to_kind=row["to_kind"],
            to_id=row["to_id"],
            to_title=row["to_title"],
            direction=direction,
            to_missing=alive is None,
        )

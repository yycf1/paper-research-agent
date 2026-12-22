"""对话会话存储：sessions 与 messages 两张表，与文献库账本同库（library.db）。

设计要点：
- 会话是「轻资产」：标题取首条消息截断，元数据只有时间戳；消息全文入库，
  重启/换端都能恢复完整上下文；
- 与 Library 相同的连接模式：每次请求自己开、用完即关（SQLite 文件库无并发写竞争）；
- check_same_thread=False：连接的创建与关闭可能落在不同线程池线程（同 Library）。
"""

from __future__ import annotations

import json
import sqlite3
import uuid
from datetime import UTC, datetime
from pathlib import Path

_SCHEMA = """
CREATE TABLE IF NOT EXISTS chat_sessions (
    id         TEXT PRIMARY KEY,
    title      TEXT NOT NULL,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS chat_messages (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    session_id    TEXT NOT NULL,
    role          TEXT NOT NULL,
    content       TEXT NOT NULL,
    intent        TEXT,
    understanding TEXT,
    notes         TEXT,
    created_at    TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_chat_messages_session ON chat_messages(session_id);
"""


class ChatStore:
    """chat_sessions / chat_messages 的读写入口。"""

    def __init__(self, db_path: Path):
        db_path.parent.mkdir(parents=True, exist_ok=True)
        self.conn = sqlite3.connect(db_path, check_same_thread=False)
        self.conn.row_factory = sqlite3.Row
        self.conn.executescript(_SCHEMA)
        self._migrate()

    def _migrate(self) -> None:
        """兼容旧会话，补齐出处、范围和结构化结果，不改动文献记录。"""
        cols = {r[1] for r in self.conn.execute("PRAGMA table_info(chat_messages)")}
        if "sources" not in cols:
            self.conn.execute("ALTER TABLE chat_messages ADD COLUMN sources TEXT")
        if "details" not in cols:
            self.conn.execute("ALTER TABLE chat_messages ADD COLUMN details TEXT")
        session_cols = {r[1] for r in self.conn.execute("PRAGMA table_info(chat_sessions)")}
        if "paper_ids" not in session_cols:
            self.conn.execute("ALTER TABLE chat_sessions ADD COLUMN paper_ids TEXT")
        self.conn.commit()

    def close(self) -> None:
        self.conn.close()

    # ---- 会话 ----

    def create_session(self, title: str = "新对话") -> str:
        sid = uuid.uuid4().hex[:12]
        now = datetime.now(UTC).isoformat(timespec="seconds")
        self.conn.execute(
            "INSERT INTO chat_sessions (id, title, created_at, updated_at) VALUES (?, ?, ?, ?)",
            (sid, title[:30] or "新对话", now, now),
        )
        self.conn.commit()
        return sid

    def list_sessions(self) -> list[dict]:
        rows = self.conn.execute(
            "SELECT s.id, s.title, s.created_at, s.updated_at,"
            " (SELECT COUNT(*) FROM chat_messages m WHERE m.session_id = s.id) AS message_count"
            " FROM chat_sessions s ORDER BY s.updated_at DESC"
        ).fetchall()
        return [dict(r) for r in rows]

    def touch_session(self, sid: str, *, title: str | None = None) -> None:
        now = datetime.now(UTC).isoformat(timespec="seconds")
        if title:
            self.conn.execute(
                "UPDATE chat_sessions SET updated_at = ?, title = ? WHERE id = ?",
                (now, title[:30], sid),
            )
        else:
            self.conn.execute(
                "UPDATE chat_sessions SET updated_at = ? WHERE id = ?", (now, sid)
            )
        self.conn.commit()

    def delete_session(self, sid: str) -> bool:
        cur = self.conn.execute("DELETE FROM chat_sessions WHERE id = ?", (sid,))
        self.conn.execute("DELETE FROM chat_messages WHERE session_id = ?", (sid,))
        self.conn.commit()
        return cur.rowcount > 0

    def get_scope(self, sid: str) -> list[str] | None:
        row = self.conn.execute("SELECT paper_ids FROM chat_sessions WHERE id = ?", (sid,)).fetchone()
        return json.loads(row[0]) if row and row[0] else None

    def set_scope(self, sid: str, paper_ids: list[str] | None) -> None:
        self.conn.execute("UPDATE chat_sessions SET paper_ids = ? WHERE id = ?",
                          (json.dumps(paper_ids), sid))
        self.conn.commit()

    # ---- 消息 ----

    def append_message(
        self,
        sid: str,
        *,
        role: str,
        content: str,
        intent: str = "",
        understanding: str = "",
        notes: list[str] | None = None,
        sources: list[dict] | None = None,
        details: dict | None = None,
        commit: bool = True,
    ) -> int:
        now = datetime.now(UTC).isoformat(timespec="seconds")
        cur = self.conn.execute(
            "INSERT INTO chat_messages (session_id, role, content, intent, understanding, notes, sources, details, created_at)"
            " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                sid, role, content, intent, understanding,
                json.dumps(notes or [], ensure_ascii=False),
                json.dumps(sources or [], ensure_ascii=False),
                json.dumps(details or {}, ensure_ascii=False),
                now,
            ),
        )
        self.conn.execute(
            "UPDATE chat_sessions SET updated_at = ? WHERE id = ?", (now, sid)
        )
        if commit:
            self.conn.commit()
        return int(cur.lastrowid)

    def append_turn(self, sid: str, question: str, answer: dict, *, details: dict) -> int:
        with self.conn:
            updated = self.conn.execute("UPDATE chat_sessions SET paper_ids=? WHERE id=?",
                                        (json.dumps(details["paper_ids"]), sid))
            if not updated.rowcount:
                raise KeyError(sid)
            user_details = {k: details[k] for k in ("paper_ids", "action") if k in details}
            if details.get("selected_quote"):
                user_details["selected_quote"] = details["selected_quote"]
            self.append_message(sid, role="user", content=question, commit=False,
                                details=user_details)
            return self.append_message(sid, role="assistant", details=details, commit=False, **answer)

    def complete_comparison(self, sid: str, question_id: int, reply_id: int, text: str,
                            details: dict, *, sources=None, notes=None) -> bool:
        with self.conn:
            updated = self.conn.execute(
                "UPDATE chat_messages SET content=?, intent='compare', details=?, sources=?, notes=?"
                " WHERE session_id=? AND id=? AND json_extract(details, '$.needs_papers')=1",
                (text, json.dumps(details, ensure_ascii=False), json.dumps(sources or [], ensure_ascii=False),
                 json.dumps(notes or [], ensure_ascii=False), sid, reply_id),
            )
            if not updated.rowcount:
                return False
            scope = {"action": "compare", "paper_ids": details["paper_ids"]}
            self.conn.execute("UPDATE chat_messages SET details=? WHERE session_id=? AND id=?",
                              (json.dumps(scope, ensure_ascii=False), sid, question_id))
            self.conn.execute("UPDATE chat_sessions SET paper_ids=?, updated_at=? WHERE id=?",
                              (json.dumps(details["paper_ids"]), datetime.now(UTC).isoformat(timespec="seconds"), sid))
        return True

    def get_messages(self, sid: str) -> list[dict]:
        rows = self.conn.execute(
            "SELECT id, role, content, intent, understanding, notes, sources, details, created_at"
            " FROM chat_messages WHERE session_id = ? ORDER BY id",
            (sid,),
        ).fetchall()
        out = []
        for r in rows:
            d = dict(r)
            d["notes"] = json.loads(d["notes"] or "[]")
            d["sources"] = json.loads(d["sources"] or "[]")
            d["details"] = json.loads(d["details"] or "{}")
            out.append(d)
        return out

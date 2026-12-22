"""v4 统一数据层：研究课题（projects）、页边批注卡片（annotations）、跨篇对比表（project_comparisons）、
课题成稿（project_drafts）与阅读进度（reading_activity），全部落在 library.db 并平滑兼容旧库迁移。
"""

from __future__ import annotations

import json
import sqlite3
import uuid
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

VALID_COLORS = ("yellow", "blue", "red")

_SCHEMA = """
CREATE TABLE IF NOT EXISTS projects (
    id          TEXT PRIMARY KEY,
    name        TEXT NOT NULL UNIQUE,
    description TEXT NOT NULL DEFAULT '',
    color       TEXT NOT NULL DEFAULT '#4f46e5',
    is_demo     INTEGER NOT NULL DEFAULT 0,
    created_at  TEXT NOT NULL,
    updated_at  TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS project_papers (
    project_id  TEXT NOT NULL,
    paper_id    TEXT NOT NULL,
    added_at    TEXT NOT NULL,
    PRIMARY KEY (project_id, paper_id)
);
CREATE INDEX IF NOT EXISTS idx_project_papers_paper ON project_papers(paper_id);

CREATE TABLE IF NOT EXISTS annotations (
    id          TEXT PRIMARY KEY,
    paper_id    TEXT NOT NULL,
    project_id  TEXT,
    color       TEXT NOT NULL DEFAULT 'yellow',
    quote       TEXT NOT NULL DEFAULT '',
    note        TEXT NOT NULL DEFAULT '',
    page        INTEGER NOT NULL DEFAULT 1,
    section     TEXT NOT NULL DEFAULT '',
    bbox        TEXT NOT NULL DEFAULT '[]',
    created_at  TEXT NOT NULL,
    updated_at  TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_annotations_paper ON annotations(paper_id, page);
CREATE INDEX IF NOT EXISTS idx_annotations_project ON annotations(project_id);

CREATE TABLE IF NOT EXISTS project_comparisons (
    id          TEXT PRIMARY KEY,
    project_id  TEXT NOT NULL,
    title       TEXT NOT NULL,
    paper_ids   TEXT NOT NULL DEFAULT '[]',
    columns     TEXT NOT NULL DEFAULT '[]',
    rows        TEXT NOT NULL DEFAULT '[]',
    warnings    TEXT NOT NULL DEFAULT '[]',
    created_at  TEXT NOT NULL,
    updated_at  TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_project_comparisons_project ON project_comparisons(project_id);

CREATE TABLE IF NOT EXISTS project_drafts (
    id                    TEXT PRIMARY KEY,
    project_id            TEXT NOT NULL DEFAULT '',
    paper_id              TEXT NOT NULL DEFAULT '',
    title                 TEXT NOT NULL,
    content               TEXT NOT NULL DEFAULT '',
    source_card_ids       TEXT NOT NULL DEFAULT '[]',
    source_comparison_ids TEXT NOT NULL DEFAULT '[]',
    created_at            TEXT NOT NULL,
    updated_at            TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_project_drafts_project ON project_drafts(project_id);

CREATE TABLE IF NOT EXISTS reading_activity (
    paper_id       TEXT PRIMARY KEY,
    last_page      INTEGER NOT NULL DEFAULT 1,
    total_pages    INTEGER NOT NULL DEFAULT 1,
    project_id     TEXT,
    last_opened_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS v4_migrations (
    name       TEXT PRIMARY KEY,
    applied_at TEXT NOT NULL
);
"""


def _now() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds")


def _new_id(prefix: str = "") -> str:
    raw = uuid.uuid4().hex[:12]
    return f"{prefix}_{raw}" if prefix else raw


class DuplicateProjectError(ValueError):
    """同名课题已存在。"""


_INITIALIZED_DBS: set[str] = set()


class ProjectStore:
    """v4 核心业务表读写入口，与 Library 共用 library.db。"""

    def __init__(self, db_path: Path):
        self.db_path = db_path
        db_path.parent.mkdir(parents=True, exist_ok=True)
        self.conn = sqlite3.connect(db_path, check_same_thread=False)
        self.conn.row_factory = sqlite3.Row
        key = str(db_path.resolve())
        if key not in _INITIALIZED_DBS or not self._has_table("v4_migrations"):
            self.conn.executescript(_SCHEMA)
            self._ensure_extra_columns()
            self._migrate_legacy_once()
            _INITIALIZED_DBS.add(key)

    def _ensure_extra_columns(self) -> None:
        cols = {row["name"] for row in self.conn.execute("PRAGMA table_info(project_drafts)").fetchall()}
        if "paper_id" not in cols:
            with self.conn:
                self.conn.execute("ALTER TABLE project_drafts ADD COLUMN paper_id TEXT NOT NULL DEFAULT ''")

    def close(self) -> None:
        self.conn.close()

    def _has_table(self, name: str) -> bool:
        return bool(
            self.conn.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (name,)
            ).fetchone()
        )

    def _backup_before_migration(self) -> Path | None:
        """首次从旧库迁移到 v4 前，使用 SQLite 在线备份 API 自动落盘快照，保障旧库零风险。"""
        if not self.db_path.is_file():
            return None
        has_legacy_data = False
        for tbl in ("papers", "groups", "topics", "notes"):
            if self._has_table(tbl):
                cnt = self.conn.execute(f"SELECT COUNT(*) FROM {tbl}").fetchone()[0]
                if cnt > 0:
                    has_legacy_data = True
                    break
        if not has_legacy_data:
            return None
        stamp = datetime.now(UTC).strftime("%Y%m%d-%H%M%S")
        backup_dir = self.db_path.parent / "backups" / f"auto-pre-v4-{stamp}"
        try:
            backup_dir.mkdir(parents=True, exist_ok=True)
            backup_file = backup_dir / self.db_path.name
            dst = sqlite3.connect(backup_file)
            try:
                self.conn.backup(dst)
            finally:
                dst.close()
            return backup_file
        except OSError:
            return None

    def _migrate_legacy_once(self) -> None:
        """幂等平滑迁移旧版 groups / papers.tag / topics / quote notes → 统一课题与页边卡片。"""
        marker = "legacy_to_v4_projects_v1"
        if self.conn.execute("SELECT 1 FROM v4_migrations WHERE name=?", (marker,)).fetchone():
            return
        self._backup_before_migration()
        now = _now()
        with self.conn:
            # 1) 旧版 groups + papers.tag → projects + project_papers
            tag_names: set[str] = set()
            if self._has_table("groups"):
                for row in self.conn.execute("SELECT name FROM groups").fetchall():
                    if row["name"] and row["name"].strip():
                        tag_names.add(row["name"].strip())
            if self._has_table("papers"):
                for row in self.conn.execute("SELECT DISTINCT tag FROM papers WHERE tag != ''").fetchall():
                    if row["tag"] and row["tag"].strip():
                        tag_names.add(row["tag"].strip())

            for name in sorted(tag_names):
                row = self.conn.execute("SELECT id FROM projects WHERE name=?", (name,)).fetchone()
                pid = row["id"] if row else _new_id("proj")
                if not row:
                    self.conn.execute(
                        "INSERT INTO projects (id, name, description, color, is_demo, created_at, updated_at)"
                        " VALUES (?, ?, ?, ?, 0, ?, ?)",
                        (pid, name, "从旧版文献分组自动迁移", "#4f46e5", now, now),
                    )
                if self._has_table("papers"):
                    for pr in self.conn.execute("SELECT source_id FROM papers WHERE tag=?", (name,)).fetchall():
                        self.conn.execute(
                            "INSERT OR IGNORE INTO project_papers (project_id, paper_id, added_at) VALUES (?, ?, ?)",
                            (pid, pr["source_id"], now),
                        )

            # 2) 旧版 topics → projects
            if self._has_table("topics"):
                for tr in self.conn.execute("SELECT id, name, description, created_at, updated_at FROM topics").fetchall():
                    name = (tr["name"] or "").strip()
                    if not name:
                        continue
                    row = self.conn.execute("SELECT id FROM projects WHERE name=?", (name,)).fetchone()
                    pid = row["id"] if row else _new_id("proj")
                    if not row:
                        self.conn.execute(
                            "INSERT INTO projects (id, name, description, color, is_demo, created_at, updated_at)"
                            " VALUES (?, ?, ?, ?, 0, ?, ?)",
                            (pid, name, tr["description"] or "", "#0ea5e9", tr["created_at"] or now, tr["updated_at"] or now),
                        )
                    if self._has_table("topic_notes") and self._has_table("notes"):
                        for pr in self.conn.execute(
                            "SELECT DISTINCT n.paper_id FROM topic_notes tn"
                            " INNER JOIN notes n ON n.id = tn.note_id"
                            " WHERE tn.topic_id = ? AND n.paper_id IS NOT NULL",
                            (tr["id"],),
                        ).fetchall():
                            self.conn.execute(
                                "INSERT OR IGNORE INTO project_papers (project_id, paper_id, added_at) VALUES (?, ?, ?)",
                                (pid, pr["paper_id"], now),
                            )

            # 3) 旧版 quote 笔记 → 页边批注卡片
            if self._has_table("notes") and self._has_table("note_blocks"):
                rows = self.conn.execute(
                    "SELECT n.id, n.title, n.body, n.paper_id, n.created_at, n.updated_at, b.payload"
                    " FROM notes n LEFT JOIN note_blocks b ON b.note_id = n.id AND b.kind = 'quote'"
                    " WHERE n.paper_id IS NOT NULL"
                ).fetchall()
                for r in rows:
                    payload = {}
                    if r["payload"]:
                        try:
                            payload = json.loads(r["payload"])
                        except ValueError:
                            payload = {}
                    quote = str(payload.get("quote") or "").strip()
                    note_body = ((r["title"] or "") + ("\n" + r["body"] if r["body"] else "")).strip()
                    if not quote and not note_body:
                        continue
                    aid = f"migrated_{r['id']}"
                    self.conn.execute(
                        "INSERT OR IGNORE INTO annotations"
                        " (id, paper_id, project_id, color, quote, note, page, section, bbox, created_at, updated_at)"
                        " VALUES (?, ?, NULL, 'yellow', ?, ?, ?, ?, '[]', ?, ?)",
                        (
                            aid,
                            r["paper_id"],
                            quote,
                            note_body,
                            int(payload.get("page") or 1),
                            str(payload.get("section") or ""),
                            r["created_at"] or now,
                            r["updated_at"] or now,
                        ),
                    )

            self.conn.execute("INSERT INTO v4_migrations (name, applied_at) VALUES (?, ?)", (marker, now))

    # ------------------------------------------------------------------
    # 课题（Projects）CRUD
    # ------------------------------------------------------------------

    def list_projects(self) -> list[dict[str, Any]]:
        has_papers = self._has_table("papers")
        if has_papers:
            rows = self.conn.execute(
                """
                SELECT p.*,
                       (SELECT COUNT(*) FROM project_papers pp
                        INNER JOIN papers pa ON pa.source_id = pp.paper_id
                        WHERE pp.project_id = p.id) AS paper_count,
                       (SELECT COUNT(*) FROM annotations a
                        WHERE a.project_id = p.id
                           OR (a.project_id IS NULL AND a.paper_id IN (
                               SELECT paper_id FROM project_papers WHERE project_id = p.id
                           ))) AS card_count,
                       (SELECT COUNT(*) FROM project_comparisons c WHERE c.project_id = p.id) AS comparison_count,
                       (SELECT COUNT(*) FROM project_drafts d WHERE d.project_id = p.id) AS draft_count
                FROM projects p
                ORDER BY p.updated_at DESC, p.created_at DESC
                """
            ).fetchall()
        else:
            rows = self.conn.execute(
                "SELECT *, 0 AS paper_count, 0 AS card_count, 0 AS comparison_count, 0 AS draft_count"
                " FROM projects ORDER BY updated_at DESC"
            ).fetchall()
        return [
            {
                "id": r["id"],
                "name": r["name"],
                "description": r["description"],
                "color": r["color"],
                "is_demo": bool(r["is_demo"]),
                "paper_count": int(r["paper_count"]),
                "card_count": int(r["card_count"]),
                "comparison_count": int(r["comparison_count"]),
                "draft_count": int(r["draft_count"]),
                "created_at": r["created_at"],
                "updated_at": r["updated_at"],
            }
            for r in rows
        ]

    def get_project(self, project_id: str) -> dict[str, Any] | None:
        items = [p for p in self.list_projects() if p["id"] == project_id]
        return items[0] if items else None

    def create_project(
        self, name: str, description: str = "", *, color: str = "#4f46e5", is_demo: bool = False
    ) -> dict[str, Any]:
        clean = name.strip()
        if not clean:
            raise ValueError("课题名称不能为空")
        if len(clean) > 80:
            raise ValueError("课题名称不能超过 80 字符")
        pid = _new_id("proj")
        now = _now()
        try:
            with self.conn:
                self.conn.execute(
                    "INSERT INTO projects (id, name, description, color, is_demo, created_at, updated_at)"
                    " VALUES (?, ?, ?, ?, ?, ?, ?)",
                    (pid, clean, description.strip(), color or "#4f46e5", int(is_demo), now, now),
                )
        except sqlite3.IntegrityError as exc:
            raise DuplicateProjectError(f"已存在同名课题：{clean}") from exc
        proj = self.get_project(pid)
        assert proj is not None
        return proj

    def update_project(self, project_id: str, *, name: str | None = None, description: str | None = None, color: str | None = None) -> dict[str, Any]:
        cur = self.get_project(project_id)
        if not cur:
            raise KeyError(f"课题不存在：{project_id}")
        new_name = cur["name"] if name is None else name.strip()
        if not new_name:
            raise ValueError("课题名称不能为空")
        new_desc = cur["description"] if description is None else description.strip()
        new_color = cur["color"] if color is None else color.strip() or cur["color"]
        now = _now()
        try:
            with self.conn:
                self.conn.execute(
                    "UPDATE projects SET name=?, description=?, color=?, updated_at=? WHERE id=?",
                    (new_name, new_desc, new_color, now, project_id),
                )
        except sqlite3.IntegrityError as exc:
            raise DuplicateProjectError(f"已存在同名课题：{new_name}") from exc
        updated = self.get_project(project_id)
        assert updated is not None
        return updated

    def delete_project(self, project_id: str) -> bool:
        with self.conn:
            self.conn.execute("DELETE FROM project_papers WHERE project_id=?", (project_id,))
            self.conn.execute("DELETE FROM project_comparisons WHERE project_id=?", (project_id,))
            self.conn.execute("UPDATE project_drafts SET project_id='' WHERE project_id=?", (project_id,))
            self.conn.execute("UPDATE annotations SET project_id=NULL WHERE project_id=?", (project_id,))
            cur = self.conn.execute("DELETE FROM projects WHERE id=?", (project_id,))
        return cur.rowcount > 0

    def touch_project(self, project_id: str) -> None:
        with self.conn:
            self.conn.execute("UPDATE projects SET updated_at=? WHERE id=?", (_now(), project_id))

    # ------------------------------------------------------------------
    # 课题论文关联（支持同一论文跨课题复用）
    # ------------------------------------------------------------------

    def project_paper_ids(self, project_id: str) -> list[str]:
        rows = self.conn.execute(
            "SELECT paper_id FROM project_papers WHERE project_id=? ORDER BY added_at DESC",
            (project_id,),
        ).fetchall()
        return [r["paper_id"] for r in rows]

    def paper_project_ids(self, paper_id: str) -> list[str]:
        rows = self.conn.execute(
            "SELECT project_id FROM project_papers WHERE paper_id=?",
            (paper_id,),
        ).fetchall()
        return [r["project_id"] for r in rows]

    def assigned_paper_ids(self) -> set[str]:
        rows = self.conn.execute("SELECT DISTINCT paper_id FROM project_papers").fetchall()
        return {r["paper_id"] for r in rows}

    def papers_projects_map(self, paper_ids: list[str]) -> dict[str, list[dict[str, str]]]:
        if not paper_ids:
            return {}
        marks = ",".join("?" for _ in paper_ids)
        rows = self.conn.execute(
            f"""
            SELECT pp.paper_id, p.id AS project_id, p.name, p.color
            FROM project_papers pp
            INNER JOIN projects p ON p.id = pp.project_id
            WHERE pp.paper_id IN ({marks})
            ORDER BY p.updated_at DESC
            """,
            paper_ids,
        ).fetchall()
        out: dict[str, list[dict[str, str]]] = {pid: [] for pid in paper_ids}
        for r in rows:
            out.setdefault(r["paper_id"], []).append({
                "id": r["project_id"],
                "name": r["name"],
                "color": r["color"],
            })
        return out

    def add_papers(self, project_id: str, paper_ids: list[str]) -> int:
        if not self.get_project(project_id):
            raise KeyError(f"课题不存在：{project_id}")
        now = _now()
        added = 0
        with self.conn:
            for sid in dict.fromkeys(paper_ids):
                cur = self.conn.execute(
                    "INSERT OR IGNORE INTO project_papers (project_id, paper_id, added_at) VALUES (?, ?, ?)",
                    (project_id, sid, now),
                )
                added += cur.rowcount
            self.conn.execute("UPDATE projects SET updated_at=? WHERE id=?", (now, project_id))
        return added

    def remove_paper(self, project_id: str, paper_id: str) -> bool:
        with self.conn:
            cur = self.conn.execute(
                "DELETE FROM project_papers WHERE project_id=? AND paper_id=?",
                (project_id, paper_id),
            )
            self.conn.execute("UPDATE projects SET updated_at=? WHERE id=?", (_now(), project_id))
        return cur.rowcount > 0

    def remove_papers(self, project_id: str, paper_ids: list[str]) -> int:
        unique = list(dict.fromkeys(pid for pid in paper_ids if pid))
        if not unique:
            return 0
        marks = ",".join("?" for _ in unique)
        with self.conn:
            cur = self.conn.execute(
                f"DELETE FROM project_papers WHERE project_id=? AND paper_id IN ({marks})",
                [project_id, *unique],
            )
            if cur.rowcount > 0:
                self.conn.execute("UPDATE projects SET updated_at=? WHERE id=?", (_now(), project_id))
        return cur.rowcount

    # ------------------------------------------------------------------
    # 页边批注卡片（三色高亮：yellow=核心结论 / blue=方法数据 / red=存疑局限）
    # ------------------------------------------------------------------

    @staticmethod
    def _row_to_card(r: sqlite3.Row) -> dict[str, Any]:
        try:
            bbox = json.loads(r["bbox"] or "[]")
        except ValueError:
            bbox = []
        return {
            "id": r["id"],
            "paper_id": r["paper_id"],
            "project_id": r["project_id"],
            "color": r["color"],
            "quote": r["quote"],
            "note": r["note"],
            "page": int(r["page"] or 1),
            "section": r["section"] or "",
            "bbox": bbox if isinstance(bbox, list) else [],
            "created_at": r["created_at"],
            "updated_at": r["updated_at"],
        }

    def list_annotations(
        self,
        *,
        paper_id: str | None = None,
        project_id: str | None = None,
        color: str | None = None,
        q: str = "",
    ) -> list[dict[str, Any]]:
        conds: list[str] = []
        params: list[Any] = []
        if paper_id:
            conds.append("a.paper_id = ?")
            params.append(paper_id)
        if project_id:
            conds.append(
                "(a.project_id = ? OR (a.project_id IS NULL AND a.paper_id IN"
                " (SELECT paper_id FROM project_papers WHERE project_id = ?)))"
            )
            params.extend([project_id, project_id])
        if color in VALID_COLORS:
            conds.append("a.color = ?")
            params.append(color)
        if q.strip():
            needle = f"%{q.strip()}%"
            conds.append("(a.quote LIKE ? OR a.note LIKE ? OR a.section LIKE ?)")
            params.extend([needle, needle, needle])
        where = (" WHERE " + " AND ".join(conds)) if conds else ""
        order = "a.page ASC, a.created_at ASC" if paper_id else "a.updated_at DESC"
        rows = self.conn.execute(f"SELECT a.* FROM annotations a{where} ORDER BY {order}", params).fetchall()
        return [self._row_to_card(r) for r in rows]

    def get_annotation(self, card_id: str) -> dict[str, Any] | None:
        r = self.conn.execute("SELECT * FROM annotations WHERE id=?", (card_id,)).fetchone()
        return self._row_to_card(r) if r else None

    def create_annotation(
        self,
        *,
        paper_id: str,
        color: str = "yellow",
        quote: str = "",
        note: str = "",
        page: int = 1,
        section: str = "",
        bbox: list[dict] | None = None,
        project_id: str | None = None,
    ) -> dict[str, Any]:
        if color not in VALID_COLORS:
            color = "yellow"
        cid = _new_id("card")
        now = _now()
        with self.conn:
            self.conn.execute(
                "INSERT INTO annotations (id, paper_id, project_id, color, quote, note, page, section, bbox, created_at, updated_at)"
                " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    cid,
                    paper_id,
                    project_id,
                    color,
                    quote.strip(),
                    note.strip(),
                    max(1, int(page or 1)),
                    section.strip()[:120],
                    json.dumps(bbox or [], ensure_ascii=False),
                    now,
                    now,
                ),
            )
            if project_id:
                self.conn.execute("UPDATE projects SET updated_at=? WHERE id=?", (now, project_id))
        card = self.get_annotation(cid)
        assert card is not None
        return card

    def update_annotation(
        self,
        card_id: str,
        *,
        color: str | None = None,
        note: str | None = None,
        quote: str | None = None,
    ) -> dict[str, Any]:
        cur = self.get_annotation(card_id)
        if not cur:
            raise KeyError(f"卡片不存在：{card_id}")
        new_color = color if color in VALID_COLORS else cur["color"]
        new_note = cur["note"] if note is None else note.strip()
        new_quote = cur["quote"] if quote is None else quote.strip()
        now = _now()
        with self.conn:
            self.conn.execute(
                "UPDATE annotations SET color=?, note=?, quote=?, updated_at=? WHERE id=?",
                (new_color, new_note, new_quote, now, card_id),
            )
        updated = self.get_annotation(card_id)
        assert updated is not None
        return updated

    def delete_annotation(self, card_id: str) -> bool:
        with self.conn:
            cur = self.conn.execute("DELETE FROM annotations WHERE id=?", (card_id,))
        return cur.rowcount > 0

    # ------------------------------------------------------------------
    # 跨篇对比表（project_comparisons）
    # ------------------------------------------------------------------

    @staticmethod
    def _row_to_comparison(r: sqlite3.Row) -> dict[str, Any]:
        return {
            "id": r["id"],
            "project_id": r["project_id"],
            "title": r["title"],
            "paper_ids": json.loads(r["paper_ids"] or "[]"),
            "columns": json.loads(r["columns"] or "[]"),
            "rows": json.loads(r["rows"] or "[]"),
            "warnings": json.loads(r["warnings"] or "[]"),
            "created_at": r["created_at"],
            "updated_at": r["updated_at"],
        }

    def list_comparisons(self, project_id: str) -> list[dict[str, Any]]:
        rows = self.conn.execute(
            "SELECT * FROM project_comparisons WHERE project_id=? ORDER BY updated_at DESC",
            (project_id,),
        ).fetchall()
        return [self._row_to_comparison(r) for r in rows]

    def get_comparison(self, comparison_id: str) -> dict[str, Any] | None:
        r = self.conn.execute("SELECT * FROM project_comparisons WHERE id=?", (comparison_id,)).fetchone()
        return self._row_to_comparison(r) if r else None

    def save_comparison(
        self,
        *,
        project_id: str,
        title: str,
        paper_ids: list[str],
        columns: list[dict],
        rows: list[dict],
        warnings: list[str],
    ) -> dict[str, Any]:
        cid = _new_id("cmp")
        now = _now()
        with self.conn:
            self.conn.execute(
                "INSERT INTO project_comparisons (id, project_id, title, paper_ids, columns, rows, warnings, created_at, updated_at)"
                " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    cid,
                    project_id,
                    title.strip() or "跨篇论文对比表",
                    json.dumps(paper_ids, ensure_ascii=False),
                    json.dumps(columns, ensure_ascii=False),
                    json.dumps(rows, ensure_ascii=False),
                    json.dumps(warnings, ensure_ascii=False),
                    now,
                    now,
                ),
            )
            self.conn.execute("UPDATE projects SET updated_at=? WHERE id=?", (now, project_id))
        saved = self.get_comparison(cid)
        assert saved is not None
        return saved

    def delete_comparison(self, comparison_id: str) -> bool:
        with self.conn:
            cur = self.conn.execute("DELETE FROM project_comparisons WHERE id=?", (comparison_id,))
        return cur.rowcount > 0

    # ------------------------------------------------------------------
    # 课题成稿（project_drafts）
    # ------------------------------------------------------------------

    @staticmethod
    def _row_to_draft(r: sqlite3.Row) -> dict[str, Any]:
        keys = r.keys()
        out: dict[str, Any] = {
            "id": r["id"],
            "project_id": r["project_id"] or "",
            "paper_id": (r["paper_id"] or "") if "paper_id" in keys else "",
            "title": r["title"],
            "content": r["content"],
            "source_card_ids": json.loads(r["source_card_ids"] or "[]"),
            "source_comparison_ids": json.loads(r["source_comparison_ids"] or "[]"),
            "created_at": r["created_at"],
            "updated_at": r["updated_at"],
        }
        if "project_name" in keys:
            out["project_name"] = r["project_name"] or ""
        if "project_color" in keys:
            out["project_color"] = r["project_color"] or ""
        return out

    def list_drafts(self, project_id: str) -> list[dict[str, Any]]:
        rows = self.conn.execute(
            "SELECT * FROM project_drafts WHERE project_id=? ORDER BY updated_at DESC",
            (project_id,),
        ).fetchall()
        return [self._row_to_draft(r) for r in rows]

    def list_notebooks(
        self,
        *,
        project_id: str | None = None,
        paper_id: str | None = None,
        q: str = "",
    ) -> list[dict[str, Any]]:
        conds: list[str] = []
        params: list[Any] = []
        if project_id:
            conds.append("d.project_id = ?")
            params.append(project_id)
        if paper_id:
            conds.append("d.paper_id = ?")
            params.append(paper_id)
        if q.strip():
            needle = f"%{q.strip()}%"
            conds.append("(d.title LIKE ? OR d.content LIKE ?)")
            params.extend([needle, needle])
        where = (" WHERE " + " AND ".join(conds)) if conds else ""
        rows = self.conn.execute(
            f"""
            SELECT d.*, p.name AS project_name, p.color AS project_color
            FROM project_drafts d
            LEFT JOIN projects p ON p.id = d.project_id
            {where}
            ORDER BY d.updated_at DESC
            """,
            params,
        ).fetchall()
        return [self._row_to_draft(r) for r in rows]

    def get_draft(self, draft_id: str) -> dict[str, Any] | None:
        r = self.conn.execute(
            """
            SELECT d.*, p.name AS project_name, p.color AS project_color
            FROM project_drafts d
            LEFT JOIN projects p ON p.id = d.project_id
            WHERE d.id=?
            """,
            (draft_id,),
        ).fetchone()
        return self._row_to_draft(r) if r else None

    def upsert_draft(
        self,
        *,
        project_id: str = "",
        paper_id: str = "",
        title: str,
        content: str,
        source_card_ids: list[str] | None = None,
        source_comparison_ids: list[str] | None = None,
        draft_id: str | None = None,
    ) -> dict[str, Any]:
        now = _now()
        pid = (project_id or "").strip()
        paper = (paper_id or "").strip()
        if draft_id and self.get_draft(draft_id):
            with self.conn:
                self.conn.execute(
                    "UPDATE project_drafts SET project_id=?, paper_id=?, title=?, content=?, source_card_ids=?, source_comparison_ids=?, updated_at=?"
                    " WHERE id=?",
                    (
                        pid,
                        paper,
                        title.strip() or "未命名笔记",
                        content,
                        json.dumps(source_card_ids or [], ensure_ascii=False),
                        json.dumps(source_comparison_ids or [], ensure_ascii=False),
                        now,
                        draft_id,
                    ),
                )
                if pid:
                    self.conn.execute("UPDATE projects SET updated_at=? WHERE id=?", (now, pid))
            out = self.get_draft(draft_id)
            assert out is not None
            return out
        did = _new_id("draft")
        with self.conn:
            self.conn.execute(
                "INSERT INTO project_drafts (id, project_id, paper_id, title, content, source_card_ids, source_comparison_ids, created_at, updated_at)"
                " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    did,
                    pid,
                    paper,
                    title.strip() or "未命名笔记",
                    content,
                    json.dumps(source_card_ids or [], ensure_ascii=False),
                    json.dumps(source_comparison_ids or [], ensure_ascii=False),
                    now,
                    now,
                ),
            )
            if pid:
                self.conn.execute("UPDATE projects SET updated_at=? WHERE id=?", (now, pid))
        out = self.get_draft(did)
        assert out is not None
        return out

    def delete_draft(self, draft_id: str) -> bool:
        with self.conn:
            cur = self.conn.execute("DELETE FROM project_drafts WHERE id=?", (draft_id,))
        return cur.rowcount > 0

    # ------------------------------------------------------------------
    # 最近阅读进度（工作台首页「继续阅读」）
    # ------------------------------------------------------------------

    def record_reading_progress(
        self, paper_id: str, *, last_page: int = 1, total_pages: int = 1, project_id: str | None = None
    ) -> dict[str, Any]:
        now = _now()
        with self.conn:
            self.conn.execute(
                "INSERT INTO reading_activity (paper_id, last_page, total_pages, project_id, last_opened_at)"
                " VALUES (?, ?, ?, ?, ?)"
                " ON CONFLICT(paper_id) DO UPDATE SET"
                " last_page=excluded.last_page,"
                " total_pages=MAX(excluded.total_pages, reading_activity.total_pages),"
                " project_id=COALESCE(excluded.project_id, reading_activity.project_id),"
                " last_opened_at=excluded.last_opened_at",
                (paper_id, max(1, last_page), max(1, total_pages), project_id, now),
            )
        return {"paper_id": paper_id, "last_page": max(1, last_page), "total_pages": max(1, total_pages), "last_opened_at": now}

    def recent_reading(self, limit: int = 6) -> list[dict[str, Any]]:
        if not self._has_table("papers"):
            return []
        rows = self.conn.execute(
            """
            SELECT ra.*, p.title, p.authors, p.year, p.pdf_path, p.status
            FROM reading_activity ra
            INNER JOIN papers p ON p.source_id = ra.paper_id
            ORDER BY ra.last_opened_at DESC
            LIMIT ?
            """,
            (limit,),
        ).fetchall()
        out = []
        for r in rows:
            out.append({
                "paper_id": r["paper_id"],
                "title": r["title"],
                "authors": json.loads(r["authors"] or "[]"),
                "year": r["year"],
                "has_local_file": bool(r["pdf_path"] and Path(r["pdf_path"]).is_file()),
                "last_page": int(r["last_page"] or 1),
                "total_pages": int(r["total_pages"] or 1),
                "project_id": r["project_id"],
                "last_opened_at": r["last_opened_at"],
            })
        return out

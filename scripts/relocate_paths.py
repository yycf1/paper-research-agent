"""项目移动后修正原文绝对路径；保留旧账本备份与历史轨迹。"""
import argparse
from pathlib import Path
import sqlite3


def relocate(root: Path, old: Path) -> int:
    count = 0
    databases = [db for db in (root / "data").rglob("library.db") if "backups" not in db.relative_to(root / "data").parts]
    for db in databases:
        backups = db.parent / "backups"
        backups.mkdir(exist_ok=True)
        with sqlite3.connect(db) as conn:
            backup_path = backups / "library-before-rename.db"
            if not backup_path.exists():
                with sqlite3.connect(backup_path) as backup:
                    conn.backup(backup)
            for sid, raw in conn.execute("SELECT source_id, pdf_path FROM papers WHERE pdf_path IS NOT NULL").fetchall():
                try:
                    suffix = Path(raw).relative_to(old)
                except ValueError:
                    continue
                conn.execute("UPDATE papers SET pdf_path=? WHERE source_id=?", (str(root / suffix), sid))
                count += 1
    # editable 包含源目录绝对路径；启动脚本同时设置 PYTHONPATH 作为兜底。
    for pth in (root / ".venv" / "Lib" / "site-packages").glob("*.pth"):
        text = pth.read_text(encoding="utf-8")
        updated = text.replace(str(old), str(root)).replace(old.as_posix(), root.as_posix())
        if updated != text:
            pth.write_text(updated, encoding="utf-8")
    return count


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("old_root", type=Path)
    args = parser.parse_args()
    root = Path(__file__).resolve().parents[1]
    print(f"Rebased {relocate(root, args.old_root)} document paths.")

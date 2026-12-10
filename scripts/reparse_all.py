#!/usr/bin/env python
"""重解析所有已有原文的论文。

解析器或解析契约升级后使用：只重跑「PDF → full_text.md + images/」这一段，
不触发知识提取（花钱）、也不重建向量索引（也花钱）。

用法：
    python scripts/reparse_all.py --dry-run      # 只列出会处理哪些
    python scripts/reparse_all.py --limit 3      # 小批验证
    python scripts/reparse_all.py                # 全量
"""

from __future__ import annotations

import argparse
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))

from paper_agent import paths  # noqa: E402
from paper_agent.config import load_config  # noqa: E402
from paper_agent.download import safe_dirname  # noqa: E402
from paper_agent.parsing import extract_markdown, readable_chars  # noqa: E402
from paper_agent.services.versions import (  # noqa: E402
    file_digest,
    parser_contract,
    save_artifact,
)

RICH_STATUSES = ("parsed", "indexed", "analyzed")


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--limit", type=int, default=0, help="只处理前 N 篇（验证用）")
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--min-chars", type=int, default=200)
    args = ap.parse_args()

    cfg = load_config()
    lib = paths.library(cfg)

    targets = [
        rec for rec in lib.list()
        if rec.status in RICH_STATUSES
        and rec.pdf_path
        and Path(rec.pdf_path).is_file()
    ]
    if args.limit:
        targets = targets[: args.limit]

    print(f"待重解析 {len(targets)} 篇（契约 {parser_contract()}）")
    if args.dry_run:
        for rec in targets[:20]:
            print("  -", rec.paper.source_id, rec.status)
        return 0

    ok = skipped = failed = 0
    started = time.time()
    for idx, rec in enumerate(targets, start=1):
        sid = rec.paper.source_id
        out_md = paths.parsed_dir(cfg) / safe_dirname(sid) / "full_text.md"
        try:
            md = extract_markdown(Path(rec.pdf_path), asset_dir=out_md.parent / "images")
        except Exception as exc:  # 单篇失败不影响其余
            failed += 1
            print(f"  [{idx}/{len(targets)}] FAIL {sid}: {str(exc)[:80]}")
            continue
        if readable_chars(md) < args.min_chars:
            skipped += 1
            print(f"  [{idx}/{len(targets)}] SKIP {sid}: 可提取文字不足")
            continue
        out_md.parent.mkdir(parents=True, exist_ok=True)
        save_artifact(out_md, md, file_digest(Path(rec.pdf_path)), cfg, parser_contract())
        ok += 1
        figs = md.count("![")
        if idx % 10 == 0 or figs:
            print(f"  [{idx}/{len(targets)}] ok {sid} ({len(md)} 字符, {figs} 图)")

    elapsed = time.time() - started
    print(f"\n完成：成功 {ok}，跳过 {skipped}，失败 {failed}，用时 {elapsed:.0f}s")
    return 0 if failed == 0 else 1


if __name__ == "__main__":
    sys.exit(main())

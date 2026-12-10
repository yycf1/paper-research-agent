"""文档解析（PDF/DOCX → 分节 Markdown）。"""

from __future__ import annotations

import re
from pathlib import Path

from paper_agent.parsing import docx as _docx
from paper_agent.parsing import pdf as _pdf

SUPPORTED_SUFFIXES = {".pdf", ".docx"}


def readable_chars(markdown: str) -> int:
    """Coverage comments and page anchors are not extracted body text."""
    return len(re.sub(r"<!--.*?-->", "", markdown, flags=re.DOTALL).strip())


def extract_markdown(
    path: str | Path,
    *,
    strip_references: bool = True,
    asset_dir: str | Path | None = None,
) -> str:
    """按扩展名分发到对应解析器；不支持的格式抛 ValueError。

    `asset_dir` 仅对 PDF 生效：插图和公式渲染成 PNG 写进该目录，
    Markdown 里以 `images/xxx.png` 相对路径引用。
    """
    path = Path(path)
    suffix = path.suffix.lower()
    if suffix == ".pdf":
        return _pdf.extract_markdown(path, strip_references=strip_references, asset_dir=asset_dir)
    if suffix == ".docx":
        return _docx.extract_markdown(path)
    raise ValueError(f"不支持的文件格式：{suffix}（支持 {sorted(SUPPORTED_SUFFIXES)}）")

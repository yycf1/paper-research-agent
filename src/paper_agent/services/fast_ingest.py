"""v4 快速入库与秒级索引服务：导入/下载后 1–3 秒内完成版面解析（含表格 + bbox）与自动向量索引。

与旧版 process_paper 的区别：
- 不强制执行耗时的 LLM experiment/report 抽取，上传 PDF 后秒级可精读、秒级可问答；
- 若 Embedding 端点暂不可用，仍保留完整 Markdown + layout.json，阅读与 BM25 检索零阻塞；
- 对旧库已有的 123 篇 PDF，首次打开阅读或被 Agent 查看大纲时惰性生成 layout.json（<0.5s）。
"""

from __future__ import annotations

import json
import time
from pathlib import Path
from typing import Callable

from paper_agent import paths
from paper_agent.download import download_pdf, safe_dirname
from paper_agent.library import Library, PaperRecord
from paper_agent.parsing import extract_markdown_with_layout, readable_chars
from paper_agent.rag.embedder import embed
from paper_agent.rag.splitter import chunk_abstract, split_markdown
from paper_agent.rag.vectorstore import VectorStore
from paper_agent.services.download_policy import has_fulltext_clue
from paper_agent.services.locks import paper_lock
from paper_agent.services.versions import (
    file_digest,
    index_current,
    index_metadata,
    parser_contract,
    save_artifact,
)


def layout_file_path(cfg: dict, sid: str) -> Path:
    return paths.parsed_dir(cfg) / safe_dirname(sid) / "layout.json"


def parsed_file_path(cfg: dict, sid: str) -> Path:
    return paths.parsed_dir(cfg) / safe_dirname(sid) / "full_text.md"


def load_layout_json(cfg: dict, sid: str) -> dict | None:
    lp = layout_file_path(cfg, sid)
    if not lp.is_file():
        return None
    try:
        data = json.loads(lp.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else None
    except (ValueError, OSError):
        return None


def _lightweight_text_layout(cfg: dict, rec: PaperRecord, sid: str) -> dict:
    parsed_path = parsed_file_path(cfg, sid)
    text = parsed_path.read_text(encoding="utf-8") if parsed_path.is_file() else (rec.paper.abstract or "")
    if not text.strip():
        return {"total_pages": 1, "pages": [], "toc": [], "tables": [], "blocks": [], "layout_ready": False}
    toc = []
    blocks = []
    page = 1
    sec = "摘要" if not parsed_path.is_file() else "开篇"
    for idx, line in enumerate(text.splitlines()):
        s = line.strip()
        if s.startswith("<!-- p.") and s.endswith("-->"):
            try:
                page = int(s.removeprefix("<!-- p.").removesuffix("-->").strip())
            except ValueError:
                pass
            continue
        if s.startswith("## "):
            sec = s[3:].strip()[:80]
            toc.append({"id": f"sec-{len(toc)}", "level": 1, "title": sec, "page": page, "y0": 0.0})
            continue
        if s and not s.startswith("<!--"):
            blocks.append({
                "id": f"txt-{idx}",
                "page": page,
                "section": sec,
                "kind": "text",
                "text": s,
                "bbox": [0.0, 0.0, 1.0, 0.1],
            })
    return {"total_pages": max(1, page), "pages": [], "toc": toc, "tables": [], "blocks": blocks, "layout_ready": False}


def fast_toc_layout(sid: str, cfg: dict, lib: Library) -> dict | None:
    """毫秒级阅读器目录接口：已有 layout.json 直接读盘，否则仅提取 PDF 内嵌书签与页数，绝不阻塞跑全页表格解析。"""
    existing = load_layout_json(cfg, sid)
    if existing is not None:
        return {**existing, "layout_ready": True}
    rec = lib.get(sid)
    if rec is None:
        return None
    if rec.pdf_path and Path(rec.pdf_path).is_file() and Path(rec.pdf_path).suffix.lower() == ".pdf":
        try:
            import pymupdf

            doc = pymupdf.open(rec.pdf_path)
            try:
                total_pages = max(1, len(doc))
                toc = []
                for idx, item in enumerate(doc.get_toc(simple=True) or []):
                    if len(item) >= 3 and item[1] and item[2] >= 1:
                        toc.append({
                            "id": f"toc-{idx}",
                            "level": int(item[0]),
                            "title": str(item[1]).strip()[:120],
                            "page": int(item[2]),
                            "y0": 0.0,
                        })
                return {
                    "total_pages": total_pages,
                    "pages": [],
                    "toc": toc,
                    "tables": [],
                    "blocks": [],
                    "layout_ready": False,
                }
            finally:
                doc.close()
        except Exception:
            return {"total_pages": 1, "pages": [], "toc": [], "tables": [], "blocks": [], "layout_ready": False}
    return _lightweight_text_layout(cfg, rec, sid)


def ensure_layout_json(sid: str, cfg: dict, lib: Library) -> dict | None:
    """读取论文版面坐标索引；旧库 PDF 尚未生成 layout.json 时就地惰性构建（不阻断主流程）。"""
    existing = load_layout_json(cfg, sid)
    if existing is not None:
        return existing
    rec = lib.get(sid)
    if rec is None:
        return None
    if rec.pdf_path and Path(rec.pdf_path).is_file():
        pdf_path = Path(rec.pdf_path)
        parsed_path = parsed_file_path(cfg, sid)
        try:
            md, layout = extract_markdown_with_layout(pdf_path, asset_dir=None)
            lp = layout_file_path(cfg, sid)
            lp.parent.mkdir(parents=True, exist_ok=True)
            lp.write_text(json.dumps(layout, ensure_ascii=False), encoding="utf-8")
            # 若原先还没解析过，顺便补写 full_text.md
            if not parsed_path.is_file() and readable_chars(md) >= 30:
                save_artifact(parsed_path, md, file_digest(pdf_path), cfg, parser_contract())
                if rec.status == "downloaded":
                    lib.set_status(sid, "parsed", error=None)
            return layout
        except Exception:
            return None
    return _lightweight_text_layout(cfg, rec, sid)


def compute_readiness(rec: PaperRecord, *, has_index: bool, is_indexing: bool = False) -> dict:
    """面向用户的极简就绪状态徽标（彻底屏蔽 discovered/parsed/analyzed/indexed 底层术语）。"""
    has_file = bool(rec.pdf_path and Path(rec.pdf_path).is_file())
    if is_indexing:
        return {"state": "indexing", "label": "索引中", "has_pdf": has_file, "can_ask": has_file or bool(rec.paper.abstract)}
    if has_file:
        if rec.status in ("parsed", "analyzed", "indexed") or has_index:
            return {"state": "ready", "label": "全文就绪", "has_pdf": True, "can_ask": True}
        return {"state": "indexing", "label": "待解析", "has_pdf": True, "can_ask": True}
    if rec.paper.abstract_only or (rec.paper.abstract and not rec.paper.pdf_urls):
        return {"state": "abstract_only", "label": "仅摘要", "has_pdf": False, "can_ask": bool(rec.paper.abstract)}
    if rec.status == "download_failed":
        return {"state": "needs_pdf", "label": "需补传 PDF", "has_pdf": False, "can_ask": bool(rec.paper.abstract)}
    return {"state": "abstract_only", "label": "待获取全文", "has_pdf": False, "can_ask": bool(rec.paper.abstract)}


def _download_fulltext(sid: str, cfg: dict, lib: Library) -> tuple[bool, str]:
    """按需下载单篇全文 PDF，返回 (是否成功或已有原文, 说明文案)。"""
    rec = lib.get(sid)
    if rec is None:
        raise ValueError(f"未找到论文：{sid}")
    if rec.status not in ("discovered", "download_failed"):
        return True, "已有原文，跳过"
    if not has_fulltext_clue(rec):
        return False, "无 OA 全文链接（仅摘要），无法下载"
    try:
        path = download_pdf(rec.paper, paths.papers_dir(cfg), proxy=cfg.get("proxy", "") or "")
    except Exception as exc:
        state = "discovered" if getattr(exc, "code", "") == "no_link" else "download_failed"
        lib.set_status(sid, state, error=str(exc)[:500])
        lib.record_download_attempt(sid, ok=False, code=getattr(exc, "code", None))
        return False, str(exc)[:200]
    lib.set_status(sid, "downloaded", error=None, pdf_path=str(path))
    lib.record_download_attempt(sid, ok=True)
    return True, f"{path.stat().st_size / 1024:.0f} KB"


def fast_prepare_paper(
    sid: str,
    cfg: dict,
    lib: Library,
    *,
    download_if_missing: bool = True,
    progress: Callable[[str, str], None] | None = None,
) -> dict:
    """3 秒级就绪流水线：按需下载 → 提取 Markdown/表格/layout.json → 向量索引（失败自动降级不阻断）。"""
    t0 = time.monotonic()

    def _emit(step: str, detail: str) -> None:
        if progress is not None:
            progress(step, detail)

    with paper_lock(lib, sid):
        rec = lib.get(sid)
        if rec is None:
            raise ValueError(f"未找到论文：{sid}")

        # 1) 按需下载全文
        if download_if_missing and (not rec.pdf_path or not Path(rec.pdf_path).is_file()):
            _emit("download", "正在获取原文 PDF…")
            dl_ok, dl_detail = _download_fulltext(sid, cfg, lib)
            rec = lib.get(sid)
            if not dl_ok and (not rec or not rec.pdf_path):
                # 仅摘要模式也能立即建立摘要索引，不锁死问答
                if rec and rec.paper.abstract.strip():
                    _emit("index", "暂无开放全文，正在为摘要建索引…")
                    idx_res = _fast_index(sid, cfg, lib, mode="abstract")
                    return {
                        "source_id": sid,
                        "state": "abstract_only",
                        "download_note": dl_detail,
                        "index_status": idx_res["status"],
                        "chunks": idx_res["chunks"],
                        "elapsed_ms": int((time.monotonic() - t0) * 1000),
                    }
                return {
                    "source_id": sid,
                    "state": "needs_pdf",
                    "download_note": dl_detail,
                    "index_status": "skipped",
                    "chunks": 0,
                    "elapsed_ms": int((time.monotonic() - t0) * 1000),
                }

        # 2) 快速解析全文 + 表格 + layout.json
        assert rec is not None
        parsed_path = parsed_file_path(cfg, sid)
        layout_path = layout_file_path(cfg, sid)
        layout_data = load_layout_json(cfg, sid)
        if rec.pdf_path and Path(rec.pdf_path).is_file():
            if not parsed_path.is_file() or layout_data is None:
                _emit("parse", "正在提取版面坐标、章节目录与表格…")
                pdf_path = Path(rec.pdf_path)
                md, layout_data = extract_markdown_with_layout(pdf_path, asset_dir=None)
                if readable_chars(md) >= 30:
                    parsed_path.parent.mkdir(parents=True, exist_ok=True)
                    save_artifact(parsed_path, md, file_digest(pdf_path), cfg, parser_contract())
                    layout_path.write_text(json.dumps(layout_data, ensure_ascii=False), encoding="utf-8")
                    if rec.status in ("discovered", "downloaded", "download_failed"):
                        lib.set_status(sid, "parsed", error=None)

        # 3) 自动向量索引（硅基流动 BAAI/bge-m3；若未配 Key 或超时，静默降级到即时 BM25）
        _emit("index", "正在构建语义检索索引…")
        mode = "fulltext" if parsed_path.is_file() else "abstract"
        idx_res = _fast_index(sid, cfg, lib, mode=mode, layout_data=layout_data)
        _emit("done", "已就绪")
        return {
            "source_id": sid,
            "state": "ready" if parsed_path.is_file() else "abstract_only",
            "index_status": idx_res["status"],
            "index_note": idx_res.get("note", ""),
            "chunks": idx_res["chunks"],
            "elapsed_ms": int((time.monotonic() - t0) * 1000),
        }


def _fast_index(
    sid: str,
    cfg: dict,
    lib: Library,
    *,
    mode: str,
    layout_data: dict | None = None,
) -> dict:
    rec = lib.get(sid)
    if rec is None:
        return {"status": "skipped", "chunks": 0, "note": "论文不存在"}
    if mode == "fulltext":
        parsed_path = parsed_file_path(cfg, sid)
        if not parsed_path.is_file():
            return {"status": "skipped", "chunks": 0, "note": "无解析正文"}
        text = parsed_path.read_text(encoding="utf-8")
        chunks = split_markdown(text, sid, rec.paper.title, layout=layout_data)
    else:
        text = rec.paper.abstract or ""
        if not text.strip():
            return {"status": "skipped", "chunks": 0, "note": "无摘要"}
        chunks = chunk_abstract(sid, rec.paper.title, text)
    if not chunks:
        return {"status": "skipped", "chunks": 0, "note": "分块为空"}

    try:
        store = VectorStore(paths.vector_dir(cfg))
        metas = index_metadata(text, chunks, cfg, mode)
        if index_current(store, sid, metas):
            return {"status": "ok", "chunks": len(chunks), "note": "索引已最新"}
        vectors = embed([c.text for c in chunks], cfg=cfg)
        store.upsert_paper_chunks(sid, [c.text for c in chunks], metas, vectors)
        if mode == "fulltext" and rec.status in ("parsed", "analyzed"):
            lib.set_status(sid, "indexed", error=None)
        return {"status": "ok", "chunks": len(chunks), "note": f"已建立 {len(chunks)} 个语义块"}
    except Exception as exc:
        # 绝不锁死：即使 Embedding 暂不可达，正文与 BM25 检索仍立即可用
        return {
            "status": "degraded",
            "chunks": len(chunks),
            "note": f"向量索引暂跳过（{type(exc).__name__}），已自动启用本地关键词与页节精读检索",
        }

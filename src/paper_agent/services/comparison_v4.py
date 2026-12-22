"""v4 轻量跨篇对比表抽取服务：支持 2–6 篇论文按维度抽取结构化对比矩阵，
每个单元格附带原版 PDF 页码与 bbox 定位引用，并自动温和提醒实验条件不可比之处。
"""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

from paper_agent import llm, paths
from paper_agent.download import safe_dirname
from paper_agent.library import Library
from paper_agent.parsing import locate_quote_in_pdf
from paper_agent.services.fast_ingest import ensure_layout_json

DEFAULT_COLUMNS = [
    {"key": "research_question", "label": "研究问题"},
    {"key": "core_method", "label": "核心方法"},
    {"key": "datasets_metrics", "label": "数据集与指标"},
    {"key": "limitations", "label": "局限性与不足"},
]

_SYSTEM_PROMPT = """你是一位严谨的学术文献对比分析专家。请根据提供的多篇论文原文片段（含页码标注 `[p.N]`），抽取一张结构化跨篇对比表。

严格输出一个合法 JSON 对象（不要输出额外解释文字），格式如下：
{
  "title": "简短精准的对比表标题",
  "warnings": [
    "如果论文之间存在数据集不同、训练/测试划分不同（如 5-fold vs fixed split）、指标定义不同或任务设定差异，用温和、客观的一句话提醒读者不可直接按数值排名；若条件一致或信息不足则说明"
  ],
  "rows": [
    {
      "paper_id": "原样填写该论文的 paper_id",
      "cells": {
        "research_question": {
          "text": "20~80字中文精炼概括",
          "page": 1,
          "quote": "来自原文的一段简短英文或中文原句关键词（15~60字符，便于在PDF高亮定位）"
        },
        "core_method": {"text": "...", "page": 3, "quote": "..."},
        "datasets_metrics": {"text": "...", "page": 4, "quote": "..."},
        "limitations": {"text": "...", "page": 6, "quote": "..."}
      }
    }
  ]
}

规则：
1. 每篇论文的所有维度都必须填写；若原文未提及某项（例如局限性未明写），填「原文未明确说明」，page 填 1，quote 留空。
2. page 必须取自输入片段中的真实 `[p.N]` 页码；quote 必须直接摘自原文对应片段以便 PDF 定位高亮。
3. 严禁编造论文中不存在的数据集或数值。"""


def _collect_paper_dossier(sid: str, cfg: dict, lib: Library, max_chars: int = 3200) -> dict[str, Any]:
    rec = lib.get(sid)
    if rec is None:
        raise ValueError(f"未找到论文：{sid}")
    p = rec.paper
    layout = ensure_layout_json(sid, cfg, lib)
    blocks = (layout or {}).get("blocks") or []

    excerpts: list[str] = []
    used = 0

    def _add(tag: str, page: int, txt: str) -> None:
        nonlocal used
        clean = re.sub(r"\s+", " ", txt).strip()
        if not clean:
            return
        piece = f"[p.{page}] ({tag}) {clean[:900]}"
        if used + len(piece) > max_chars:
            return
        excerpts.append(piece)
        used += len(piece)

    if p.abstract:
        _add("Abstract", 1, p.abstract)

    # 优先挑选：引言/方法/实验/表格/结果/局限/结论块
    priority_kw = (
        "abstract", "introduction", "method", "approach", "architecture", "framework",
        "experiment", "dataset", "result", "evaluation", "table", "limitation", "discussion", "conclusion",
        "方法", "实验", "数据集", "结果", "局限", "结论",
    )
    tables = [b for b in blocks if b.get("kind") == "table"]
    prio = [
        b for b in blocks
        if b.get("kind") == "text"
        and any(k in (b.get("section") or "").lower() for k in priority_kw)
    ]
    others = [b for b in blocks if b.get("kind") == "text" and b not in prio]

    # 先放每篇前几块（引言/摘要）、核心章节与表格、末尾局限/结论
    ordered = [*blocks[:3], *tables[:3], *prio[:10], *others[-3:]]
    seen_ids: set[str] = set()
    for b in ordered:
        bid = str(b.get("id") or "")
        if bid and bid in seen_ids:
            continue
        seen_ids.add(bid)
        kind_tag = "Table" if b.get("kind") == "table" else (b.get("section") or "Body")
        _add(kind_tag, int(b.get("page") or 1), str(b.get("text") or ""))

    if not excerpts:
        parsed_path = paths.parsed_dir(cfg) / safe_dirname(sid) / "full_text.md"
        if parsed_path.is_file():
            raw = parsed_path.read_text(encoding="utf-8")[:max_chars]
            _add("FullText", 1, raw)

    return {
        "paper_id": sid,
        "title": p.title,
        "year": p.year,
        "authors": p.authors[:5],
        "pdf_path": rec.pdf_path,
        "dossier": "\n".join(excerpts) or "（仅有题录信息，暂无全文与摘要）",
    }


def generate_comparison_matrix(
    paper_ids: list[str],
    *,
    cfg: dict,
    lib: Library,
    focus: str = "",
    columns: list[dict[str, str]] | None = None,
    model_override: str | None = None,
) -> dict[str, Any]:
    """抽取 2–6 篇论文的结构化对比表并回填 PDF bbox 定位信息。"""
    unique_ids = list(dict.fromkeys(paper_ids))
    if len(unique_ids) < 2 or len(unique_ids) > 6:
        raise ValueError("跨篇对比需要选择 2～6 篇不同论文")

    cols = columns or list(DEFAULT_COLUMNS)
    dossiers = [_collect_paper_dossier(sid, cfg, lib) for sid in unique_ids]
    dossier_map = {d["paper_id"]: d for d in dossiers}

    col_desc = "\n".join(f"- `{c['key']}`：{c['label']}" for c in cols)
    user_parts = [f"需要对比的维度（key 必须完全匹配）：\n{col_desc}"]
    if focus.strip():
        user_parts.append(f"用户特别关注的对比重点：{focus.strip()}")
    user_parts.append("\n以下是待对比论文资料：")
    for idx, d in enumerate(dossiers, 1):
        user_parts.append(
            f"\n--- 论文 {idx} ---\npaper_id: {d['paper_id']}\ntitle: {d['title']}\nyear: {d['year']}\n{d['dossier']}"
        )

    messages = [
        {"role": "system", "content": _SYSTEM_PROMPT},
        {"role": "user", "content": "\n".join(user_parts)},
    ]

    # 使用流式接口（复用模型切换与防过期拦截），聚合成完整 JSON。
    # 混合推理模型（如 GLM-5.3-Flash）在部分网关下即使传 thinking=False 仍会消耗数千
    # reasoning tokens 计入 max_tokens，因此首轮给足 8192，若仍被截断/为空自动升档 16384 重试一次。
    llm_cfg = dict(cfg)
    if model_override:
        llm_cfg = {**cfg, "llm": {**(cfg.get("llm") or {}), "model": model_override}}

    usage: dict = {"prompt": 0, "completion": 0}
    parsed: dict[str, Any] | None = None
    last_err: Exception | None = None
    for budget in (8192, 16384):
        chunks: list[str] = []
        step_usage: dict = {}
        for ev in llm.stream_chat_with_tools(
            messages,
            tools=None,
            max_tokens=budget,
            temperature=0.1,
            cfg=llm_cfg,
            thinking=False,
            timeout=120,
        ):
            if ev["type"] == "content":
                chunks.append(ev["delta"])
            elif ev["type"] == "complete":
                step_usage = ev["response"].usage or {}
        usage["prompt"] += int(step_usage.get("prompt", 0) or 0)
        usage["completion"] += int(step_usage.get("completion", 0) or 0)
        if step_usage.get("model"):
            usage["model"] = step_usage["model"]

        raw_text = "".join(chunks).strip()
        try:
            parsed = llm.parse_json_reply(raw_text)
            break
        except Exception as exc:
            last_err = exc
            continue

    if parsed is None:
        raise ValueError(f"模型未返回有效的对比表 JSON：{last_err}") from last_err

    raw_rows = parsed.get("rows") or []
    by_pid = {str(r.get("paper_id") or ""): r for r in raw_rows if isinstance(r, dict)}

    final_rows: list[dict[str, Any]] = []
    for sid in unique_ids:
        d = dossier_map[sid]
        src_row = by_pid.get(sid) or {}
        src_cells = src_row.get("cells") if isinstance(src_row.get("cells"), dict) else {}
        pdf_path = Path(d["pdf_path"]) if d.get("pdf_path") and Path(d["pdf_path"]).is_file() else None
        out_cells: dict[str, Any] = {}
        for col in cols:
            key = col["key"]
            cell = src_cells.get(key)
            if isinstance(cell, str):
                text, page, quote = cell, 1, ""
            elif isinstance(cell, dict):
                text = str(cell.get("text") or "原文未明确说明").strip()
                try:
                    page = max(1, int(cell.get("page") or 1))
                except (TypeError, ValueError):
                    page = 1
                quote = str(cell.get("quote") or "").strip()
            else:
                text, page, quote = "原文未明确说明", 1, ""
            citations: list[dict[str, Any]] = []
            if text and text != "原文未明确说明":
                bbox: list[dict] = []
                loc_page = page
                if pdf_path and pdf_path.suffix.lower() == ".pdf" and quote:
                    loc = locate_quote_in_pdf(pdf_path, quote, page=page)
                    if loc:
                        loc_page = loc["page"]
                        bbox = loc["rects"]
                citations.append({
                    "paper_id": sid,
                    "title": d["title"],
                    "page": loc_page,
                    "quote": quote[:160],
                    "bbox": bbox,
                })
            out_cells[key] = {"text": text, "citations": citations}
        final_rows.append({
            "paper_id": sid,
            "title": d["title"],
            "year": d["year"],
            "cells": out_cells,
        })

    warnings = [str(w).strip() for w in (parsed.get("warnings") or []) if str(w).strip()]
    if not warnings:
        warnings = ["提示：跨篇指标对比请务必结合各自数据集、样本划分与评估协议综合解读。"]

    return {
        "title": str(parsed.get("title") or focus.strip() or f"{len(unique_ids)} 篇论文结构化对比").strip()[:80],
        "paper_ids": unique_ids,
        "columns": cols,
        "rows": final_rows,
        "warnings": warnings,
        "usage": usage,
    }

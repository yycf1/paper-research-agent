"""研究笔记 Agent 流式润色与 Markdown / Word 导出服务。"""

from __future__ import annotations

import io
import json
import re
from collections.abc import Iterator
from typing import Any

from docx import Document
from docx.enum.text import WD_ALIGN_PARAGRAPH
from docx.oxml import OxmlElement
from docx.oxml.ns import qn
from docx.shared import Pt, RGBColor

from paper_agent import llm

_UNSAFE_FILENAME_RE = re.compile(r'[<>:"/\\|?*\x00-\x1f]+')
_QUOTE_BLOCK_RE = re.compile(r":::quote(\{[^\n]*\})\r?\n([\s\S]*?)\r?\n:::", re.MULTILINE)


def expand_quote_blocks(markdown: str) -> str:
    """将笔记编辑器中的 :::quote{...} 结构化原文摘录块转为标准 Markdown 引用块，用于导出与 AI 润色。"""
    if not markdown or ":::quote" not in markdown:
        return markdown or ""

    def _replace(match: re.Match[str]) -> str:
        raw_meta = match.group(1)
        body = (match.group(2) or "").strip()
        try:
            meta = json.loads(raw_meta)
        except ValueError:
            meta = {}
        title = str(meta.get("title") or "").strip()
        page = meta.get("page")
        note = str(meta.get("note") or "").strip()
        source = ""
        if title and page:
            source = f"（《{title}》, p.{page}）"
        elif title:
            source = f"（《{title}》）"
        lines: list[str] = []
        if body:
            quote_text = " ".join(ln.strip() for ln in body.splitlines() if ln.strip())
            lines.append(f"> “{quote_text}”{source}")
        elif source:
            lines.append(f"> {source}")
        if note:
            lines.append(f"> 批注：{note}")
        return "\n".join(lines)

    return _QUOTE_BLOCK_RE.sub(_replace, markdown)


def safe_filename(title: str, fallback: str = "research-draft") -> str:
    cleaned = _UNSAFE_FILENAME_RE.sub("_", (title or "").strip()).strip(". ")
    return cleaned[:80] or fallback


_OUTER_MD_FENCE_RE = re.compile(r"^\s*```(?:markdown|md)?\s*\r?\n([\s\S]*?)\r?\n```\s*$", re.IGNORECASE)


def strip_outer_markdown_fence(text: str) -> str:
    raw = (text or "").strip()
    m = _OUTER_MD_FENCE_RE.match(raw)
    return m.group(1).strip() if m else raw


def extract_quote_placeholders(markdown: str) -> tuple[str, dict[str, str], list[str]]:
    """将 :::quote{...} 结构化原文摘录卡暂替换为 [[QUOTE_CARD_N]] 占位符，防止 AI 改写时丢失 PDF 溯源回跳能力。"""
    if not markdown or ":::quote" not in markdown:
        return markdown or "", {}, []
    mapping: dict[str, str] = {}
    summaries: list[str] = []

    def _repl(match: re.Match[str]) -> str:
        idx = len(mapping) + 1
        token = f"[[QUOTE_CARD_{idx}]]"
        mapping[token] = match.group(0)
        try:
            meta = json.loads(match.group(1))
        except ValueError:
            meta = {}
        title = str(meta.get("title") or "").strip()
        page = meta.get("page") or 1
        note = str(meta.get("note") or "").strip()
        quote = " ".join(ln.strip() for ln in (match.group(2) or "").splitlines() if ln.strip())[:160]
        summaries.append(f"- {token}：《{title}》p.{page} 摘录「{quote}」" + (f"；批注：{note[:100]}" if note else ""))
        return token

    replaced = _QUOTE_BLOCK_RE.sub(_repl, markdown)
    return replaced, mapping, summaries


def restore_quote_placeholders(markdown: str, mapping: dict[str, str]) -> str:
    """将 AI 输出中的 [[QUOTE_CARD_N]] 占位符无损还原为原始 :::quote 块；若 AI 遗漏则安全附在文末。"""
    clean = strip_outer_markdown_fence(markdown)
    if not mapping:
        return clean
    missing: list[str] = []
    out = clean
    for token, original_block in mapping.items():
        if token in out:
            out = out.replace(token, f"\n\n{original_block}\n\n")
        else:
            missing.append(original_block)
    if missing:
        out = out.rstrip() + "\n\n## 原文摘录备份\n\n" + "\n\n".join(missing)
    return re.sub(r"\n{3,}", "\n\n", out).strip()


def stream_synthesize_draft(
    project: dict[str, Any] | None,
    material_markdown: str,
    *,
    title: str = "",
    instruction: str = "",
    mode: str = "replace",
    context_summary: str = "",
    cfg: dict,
    model_override: str | None = None,
) -> Iterator[dict]:
    """流式调用模型进行研究笔记起草、续写或串联润色，保留原文页码引用与 :::quote 摘录卡。"""
    has_material = bool((material_markdown or "").strip())
    is_append = mode == "append" and has_material

    if is_append:
        clean_material = expand_quote_blocks(material_markdown)
        sys_prompt = (
            "你是一位严谨的学术写作与科研笔记助手。请结合用户已有的研究笔记内容、课题参考资料与具体指令，"
            "在现有笔记之后**续写或补充新的 Markdown 章节**。\n"
            "严格遵守以下要求：\n"
            "1. **只输出需要新增续写的 Markdown 内容**，不要重复改写或复述前文已有段落；\n"
            "2. 善用规范的 Markdown 排版（## / ### 标题层级、要点列表、GFM 表格、加粗关键结论、- [ ] 待验证项）；\n"
            "3. 忠实于所提供的论文与摘录素材，不得编造未出现的实验数值，引用论文时注明（《论文名》, p.N）；\n"
            "4. 直接输出干净的 Markdown，不要使用外层 ```markdown 围栏，不要寒暄。"
        )
    elif not has_material:
        clean_material = ""
        sys_prompt = (
            "你是一位严谨的学术写作与科研笔记助手。请根据用户的笔记标题、写作要求与课题参考资料，"
            "从零起草一篇结构清晰、排版精致的研究笔记（标准 GFM Markdown 格式）。\n"
            "严格遵守以下要求：\n"
            "1. 善用 ## / ### 标题层级、要点列表、对比表格、**关键结论加粗**与 `- [ ]` 待验证清单；\n"
            "2. 若提供了课题论文或高亮摘录，请充分融入并保留（《论文名》, p.N）出处标注，不要编造未出现的实验数值；\n"
            "3. 直接输出干净的 Markdown 正文，不要使用外层 ```markdown 围栏，不要寒暄。"
        )
    else:
        clean_material, quote_map, quote_summaries = extract_quote_placeholders(material_markdown)
        quote_rule = (
            "3. 原文中的 `[[QUOTE_CARD_N]]` 代表可点击回跳 PDF 的原文摘录卡片，**请把这些占位符原样保留在最合适的论述位置（单独成行），切勿改写或删掉**；\n"
            if quote_map
            else "3. 如果素材中包含表格，保留或精炼 GFM Markdown 表格；\n"
        )
        sys_prompt = (
            "你是一位严谨的学术写作与文献综述助手。请将用户提供的笔记、原文摘录与对比素材，"
            "按照用户的写作要求整理润色为一篇结构清晰、论证连贯、排版专业的研究笔记（标准 GFM Markdown 格式）。\n"
            "严格遵守以下要求：\n"
            "1. 忠实于所提供的素材与摘录，不得编造未出现的实验数值或论文结论；\n"
            "2. 保留每一条关键论断对应的论文标题与页码标注（如（《论文名》, p.4）），方便作者回溯原文；\n"
            f"{quote_rule}"
            "4. 直接输出干净的 Markdown 文档，不要使用外层 ```markdown 围栏，不要多余寒暄。"
        )
        if quote_summaries:
            clean_material += "\n\n【上述占位符对应的摘录卡内容参考（只读，输出时只需保留对应 [[QUOTE_CARD_N]] 标记）】：\n" + "\n".join(quote_summaries)

    user_parts: list[str] = []
    if project and project.get("name"):
        user_parts.append(f"所属课题：{project['name']}" + (f"（{project['description']}）" if project.get("description") else ""))
    if title.strip():
        user_parts.append(f"笔记标题：{title.strip()}")
    if instruction.strip():
        user_parts.append(f"用户具体写作要求：{instruction.strip()}")
    if context_summary.strip():
        user_parts.append(f"当前课题关联文献与高亮摘录参考：\n{context_summary[:6000]}")
    if clean_material:
        label = "已有笔记前文（请在其后继续补充，不要重复输出前文）" if is_append else "当前笔记与摘录素材"
        user_parts.append(f"{label}：\n\n{clean_material[:22000]}")

    messages = [
        {"role": "system", "content": sys_prompt},
        {"role": "user", "content": "\n\n".join(user_parts) or "请帮我起草一篇结构清晰的科研文献阅读笔记模板。"},
    ]
    yield from llm.stream_chat_with_tools(
        messages,
        tools=None,
        max_tokens=8192,
        temperature=0.3,
        cfg=cfg,
        model_override=model_override,
    )


def _set_cell_shading(cell, fill_hex: str) -> None:
    tc_pr = cell._tc.get_or_add_tcPr()
    shd = OxmlElement("w:shd")
    shd.set(qn("w:fill"), fill_hex)
    tc_pr.append(shd)


def _add_inline_runs(paragraph, text: str) -> None:
    """解析行内 **加粗**、`代码`、*斜体* 并写入 Word 段落。"""
    pattern = re.compile(r"(\*\*[^*]+\*\*|`[^`]+`|\*[^*]+\*)")
    pos = 0
    for m in pattern.finditer(text):
        if m.start() > pos:
            paragraph.add_run(text[pos : m.start()])
        tok = m.group(0)
        if tok.startswith("**") and tok.endswith("**"):
            run = paragraph.add_run(tok[2:-2])
            run.bold = True
        elif tok.startswith("`") and tok.endswith("`"):
            run = paragraph.add_run(tok[1:-1])
            run.font.name = "Consolas"
            run.font.size = Pt(9.5)
        elif tok.startswith("*") and tok.endswith("*"):
            run = paragraph.add_run(tok[1:-1])
            run.italic = True
        pos = m.end()
    if pos < len(text):
        paragraph.add_run(text[pos:])


def markdown_to_docx_bytes(title: str, markdown: str) -> bytes:
    """将课题成稿与研究笔记 Markdown 转为排版清爽的 Word (.docx) 字节流。"""
    doc = Document()
    normal = doc.styles["Normal"]
    normal.font.name = "Calibri"
    normal.font.size = Pt(10.5)
    normal._element.rPr.rFonts.set(qn("w:eastAsia"), "Microsoft YaHei")

    lines = expand_quote_blocks(markdown or "").splitlines()
    i = 0
    n = len(lines)
    has_h1 = False

    while i < n:
        line = lines[i]
        stripped = line.strip()
        if not stripped:
            i += 1
            continue

        # Markdown 表格块
        if stripped.startswith("|") and i + 1 < n and re.match(r"^\|[\s:|-]+\|?$", lines[i + 1].strip()):
            tbl_lines = [stripped]
            i += 2  # 跳过分隔行
            while i < n and lines[i].strip().startswith("|"):
                tbl_lines.append(lines[i].strip())
                i += 1
            parsed_rows = []
            for tl in tbl_lines:
                cells = [c.strip().replace("\\|", "|") for c in tl.strip("|").split("|")]
                parsed_rows.append(cells)
            if parsed_rows:
                col_count = max(len(r) for r in parsed_rows)
                table = doc.add_table(rows=len(parsed_rows), cols=col_count)
                table.style = "Table Grid"
                for r_idx, row_vals in enumerate(parsed_rows):
                    row = table.rows[r_idx]
                    for c_idx in range(col_count):
                        val = row_vals[c_idx] if c_idx < len(row_vals) else ""
                        cell = row.cells[c_idx]
                        cell.text = ""
                        p = cell.paragraphs[0]
                        _add_inline_runs(p, val)
                        for run in p.runs:
                            run.font.size = Pt(9.5)
                            if r_idx == 0:
                                run.bold = True
                        if r_idx == 0:
                            _set_cell_shading(cell, "EEF2FF")
                doc.add_paragraph("")
            continue

        # 标题
        if stripped.startswith("# "):
            has_h1 = True
            h = doc.add_heading(stripped[2:].strip(), level=0)
            h.alignment = WD_ALIGN_PARAGRAPH.LEFT
            i += 1
            continue
        if stripped.startswith("## "):
            doc.add_heading(stripped[3:].strip(), level=1)
            i += 1
            continue
        if stripped.startswith("### "):
            doc.add_heading(stripped[4:].strip(), level=2)
            i += 1
            continue
        if stripped.startswith("#### "):
            doc.add_heading(stripped[5:].strip(), level=3)
            i += 1
            continue

        # 引用块
        if stripped.startswith(">"):
            q_lines = []
            while i < n and lines[i].strip().startswith(">"):
                q_lines.append(lines[i].strip().lstrip(">").strip())
                i += 1
            p = doc.add_paragraph()
            p.paragraph_format.left_indent = Pt(18)
            run_bar = p.add_run("▎ ")
            run_bar.font.color.rgb = RGBColor(0x4F, 0x46, 0xE5)
            _add_inline_runs(p, " ".join(q_lines))
            for r in p.runs[1:]:
                r.font.color.rgb = RGBColor(0x4B, 0x55, 0x63)
                r.font.size = Pt(9.5)
            continue

        # 无序列表
        if re.match(r"^[-*+]\s+", stripped):
            text = re.sub(r"^[-*+]\s+", "", stripped)
            p = doc.add_paragraph(style="List Bullet")
            _add_inline_runs(p, text)
            i += 1
            continue

        # 有序列表
        if re.match(r"^\d+\.\s+", stripped):
            text = re.sub(r"^\d+\.\s+", "", stripped)
            p = doc.add_paragraph(style="List Number")
            _add_inline_runs(p, text)
            i += 1
            continue

        # 普通段落
        p = doc.add_paragraph()
        _add_inline_runs(p, stripped)
        i += 1

    if not has_h1 and title:
        # 若用户正文无一级标题，顶部无需重复插入空内容，已在正常段落体现
        pass

    buf = io.BytesIO()
    doc.save(buf)
    return buf.getvalue()

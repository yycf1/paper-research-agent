import { Marked, type Tokens } from "marked";
import type { JSONContent } from "@tiptap/core";
import { formatQuoteFence } from "./notebookBlocks";
import type { BBoxRect, HighlightColor } from "./types";

export interface PaperQuoteAttrs {
  paperId: string;
  title: string;
  page: number;
  color: HighlightColor;
  quote: string;
  note: string;
  sourceLabel?: string;
  bbox?: BBoxRect[];
}

const QUOTE_BLOCK_RE = /:::quote(\{[^\n]*\})\r?\n([\s\S]*?)\r?\n:::/g;

function escapeHtmlAttr(raw: string): string {
  return raw
    .replace(/&/g, "&amp;")
    .replace(/"/g, "&quot;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;");
}

/** 将普通文本中的 ==高亮== 转为 <mark>，严格跳过围栏代码块与行内代码 */
function preprocessHighlights(md: string): string {
  const parts = md.split(/(```[\s\S]*?```|`[^`\n]+`)/g);
  return parts
    .map((part, idx) => {
      if (idx % 2 === 1) return part;
      return part.replace(/==([^=\n]+)==/g, "<mark>$1</mark>");
    })
    .join("");
}

const notebookMarked = new Marked({
  gfm: true,
  breaks: false,
});

notebookMarked.use({
  renderer: {
    checkbox() {
      // Tiptap TaskItem 通过 data-checked 渲染复选框，跳过 marked 默认的 disabled <input>
      return "";
    },
    list(token: Tokens.List) {
      const hasTask = token.items.some(
        (it) => it.task || /^\[[ xX]\](?:\s|$)/.test((it.text || "").trim()),
      );
      if (!hasTask) return false;
      let body = "";
      for (const item of token.items) {
        let checked = Boolean(item.checked);
        let inner = this.parser.parse(item.tokens).trim();
        if (!item.task) {
          const m = inner.match(/^(<p>)?\[([ xX])\]\s*/);
          if (m) {
            checked = m[2].toLowerCase() === "x";
            inner = (m[1] || "") + inner.slice(m[0].length);
          }
        }
        const wrapped = /^\s*<(p|ul|ol|blockquote|pre|h[1-6]|div)\b/i.test(inner)
          ? inner
          : `<p>${inner}</p>`;
        body += `<li data-type="taskItem" data-checked="${checked ? "true" : "false"}">${wrapped}</li>\n`;
      }
      return `<ul data-type="taskList">\n${body}</ul>\n`;
    },
  },
});

function parseQuoteAttrs(rawJson: string, rawBody: string): PaperQuoteAttrs {
  let meta: Record<string, unknown> = {};
  try {
    meta = JSON.parse(rawJson);
  } catch {
    meta = {};
  }
  const rawColor = String(meta.color || "yellow");
  const color: HighlightColor = rawColor === "blue" || rawColor === "red" ? rawColor : "yellow";
  return {
    paperId: String(meta.paperId || ""),
    title: String(meta.title || ""),
    page: Number(meta.page) || 1,
    color,
    quote: (rawBody || "").trim(),
    note: String(meta.note || ""),
    sourceLabel: meta.sourceLabel ? String(meta.sourceLabel) : undefined,
    bbox: Array.isArray(meta.bbox) ? (meta.bbox as BBoxRect[]) : undefined,
  };
}

/** 将 PaperDesk 笔记 Markdown（含 :::quote{...} 原文摘录块、GFM 表格、待办清单、高亮）解析为 Tiptap HTML */
export function markdownToTiptapHtml(markdown: string): string {
  const src = (markdown || "").replace(/\r\n/g, "\n");
  if (!src.trim()) return "<p></p>";

  const chunks: string[] = [];
  let cursor = 0;

  for (const match of src.matchAll(QUOTE_BLOCK_RE)) {
    const idx = match.index ?? 0;
    const before = src.slice(cursor, idx).trim();
    if (before) {
      const html = notebookMarked.parse(preprocessHighlights(before));
      if (typeof html === "string" && html.trim()) chunks.push(html.trim());
    }
    const attrs = parseQuoteAttrs(match[1], match[2]);
    chunks.push(`<div data-paper-quote="true" data-quote-payload="${escapeHtmlAttr(JSON.stringify(attrs))}"></div>`);
    cursor = idx + match[0].length;
  }

  const tail = src.slice(cursor).trim();
  if (tail) {
    const html = notebookMarked.parse(preprocessHighlights(tail));
    if (typeof html === "string" && html.trim()) chunks.push(html.trim());
  }

  return chunks.length > 0 ? chunks.join("\n") : "<p></p>";
}

function wrapMarkWithWhitespace(text: string, open: string, close: string): string {
  if (!text) return "";
  const leading = text.match(/^\s*/)?.[0] ?? "";
  const trailing = text.match(/\s*$/)?.[0] ?? "";
  const core = text.slice(leading.length, text.length - trailing.length);
  if (!core) return text;
  return `${leading}${open}${core}${close}${trailing}`;
}

function renderInlineNodes(nodes?: JSONContent[]): string {
  if (!nodes || nodes.length === 0) return "";
  let out = "";
  for (const node of nodes) {
    if (node.type === "hardBreak") {
      out += "  \n";
      continue;
    }
    if (node.type !== "text") continue;
    let txt = node.text || "";
    const marks = node.marks || [];
    const hasCode = marks.some((m) => m.type === "code");

    if (hasCode) {
      const fence = txt.includes("`") ? "``" : "`";
      const pad = txt.startsWith("`") || txt.endsWith("`") ? " " : "";
      txt = `${fence}${pad}${txt}${pad}${fence}`;
    } else {
      for (const mark of marks) {
        if (mark.type === "bold") txt = wrapMarkWithWhitespace(txt, "**", "**");
        else if (mark.type === "italic") txt = wrapMarkWithWhitespace(txt, "*", "*");
        else if (mark.type === "strike") txt = wrapMarkWithWhitespace(txt, "~~", "~~");
        else if (mark.type === "underline") txt = wrapMarkWithWhitespace(txt, "<u>", "</u>");
        else if (mark.type === "highlight") txt = wrapMarkWithWhitespace(txt, "==", "==");
      }
    }

    const linkMark = marks.find((m) => m.type === "link");
    if (linkMark && linkMark.attrs?.href) {
      const href = String(linkMark.attrs.href).trim();
      if (href) {
        txt = `[${txt}](${href})`;
      }
    }
    out += txt;
  }
  return out;
}

function renderListItem(item: JSONContent, prefix: string, indent: string): string {
  const children = item.content || [];
  if (children.length === 0) return `${indent}${prefix}`;
  const lines: string[] = [];
  children.forEach((child, idx) => {
    if (child.type === "paragraph") {
      const text = renderInlineNodes(child.content);
      if (idx === 0) {
        lines.push(`${indent}${prefix}${text}`);
      } else {
        lines.push(`${indent}  ${text}`);
      }
    } else if (child.type === "bulletList" || child.type === "orderedList" || child.type === "taskList") {
      const nested = renderBlockNode(child, `${indent}  `);
      if (nested) lines.push(nested);
    } else {
      const block = renderBlockNode(child, `${indent}  `);
      if (idx === 0) {
        lines.push(`${indent}${prefix}${block.trimStart()}`);
      } else if (block) {
        lines.push(block);
      }
    }
  });
  return lines.join("\n");
}

function renderTable(node: JSONContent): string {
  const rows = (node.content || []).filter((r) => r.type === "tableRow");
  if (rows.length === 0) return "";

  const matrix: string[][] = rows.map((row) =>
    (row.content || []).map((cell) => {
      const cellParts = (cell.content || [])
        .map((c) => renderInlineNodes(c.content))
        .filter((s) => s.length > 0);
      return cellParts.join("<br>").replace(/\|/g, "\\|").replace(/\n/g, "<br>").trim();
    }),
  );

  const colCount = Math.max(1, ...matrix.map((r) => r.length));
  const norm = (row: string[]) => {
    const padded = Array.from({ length: colCount }, (_, i) => row[i] ?? "");
    return `| ${padded.join(" | ")} |`;
  };

  const lines: string[] = [
    norm(matrix[0]),
    `| ${Array.from({ length: colCount }, () => "---").join(" | ")} |`,
  ];
  for (let i = 1; i < matrix.length; i += 1) {
    lines.push(norm(matrix[i]));
  }
  return lines.join("\n");
}

function renderBlockNode(node: JSONContent, indent = ""): string {
  switch (node.type) {
    case "paragraph": {
      const text = renderInlineNodes(node.content);
      return text ? `${indent}${text}` : "";
    }
    case "heading": {
      const level = Math.max(1, Math.min(6, Number(node.attrs?.level) || 2));
      const text = renderInlineNodes(node.content);
      return `${indent}${"#".repeat(level)} ${text}`;
    }
    case "bulletList": {
      return (node.content || [])
        .map((it) => renderListItem(it, "- ", indent))
        .filter(Boolean)
        .join("\n");
    }
    case "orderedList": {
      const start = Number(node.attrs?.start) || 1;
      return (node.content || [])
        .map((it, i) => renderListItem(it, `${start + i}. `, indent))
        .filter(Boolean)
        .join("\n");
    }
    case "taskList": {
      return (node.content || [])
        .map((it) => {
          const checked = Boolean(it.attrs?.checked);
          return renderListItem(it, checked ? "- [x] " : "- [ ] ", indent);
        })
        .filter(Boolean)
        .join("\n");
    }
    case "blockquote": {
      const inner = (node.content || [])
        .map((c) => renderBlockNode(c, ""))
        .filter((s) => s.length > 0)
        .join("\n\n");
      if (!inner) return `${indent}> `;
      return inner
        .split("\n")
        .map((ln) => `${indent}> ${ln}`)
        .join("\n");
    }
    case "codeBlock": {
      const lang = String(node.attrs?.language || "").trim();
      const code = (node.content || []).map((c) => c.text || "").join("");
      const fence = code.includes("```") ? "````" : "```";
      return `${indent}${fence}${lang}\n${code}\n${indent}${fence}`;
    }
    case "horizontalRule": {
      return `${indent}---`;
    }
    case "table": {
      return renderTable(node);
    }
    case "paperQuote": {
      const a = (node.attrs || {}) as Partial<PaperQuoteAttrs>;
      const color: HighlightColor = a.color === "blue" || a.color === "red" ? a.color : "yellow";
      return formatQuoteFence({
        paperId: a.paperId || "",
        title: a.title || "",
        page: Number(a.page) || 1,
        color,
        quote: String(a.quote || ""),
        note: String(a.note || ""),
        sourceLabel: a.sourceLabel || undefined,
        bbox: Array.isArray(a.bbox) ? a.bbox : undefined,
      });
    }
    default: {
      if (node.content) {
        return node.content.map((c) => renderBlockNode(c, indent)).filter(Boolean).join("\n\n");
      }
      return "";
    }
  }
}

/** 将 Tiptap 文档 JSON 无损序列化回 PaperDesk Markdown（完整保留 :::quote{...} 原文摘录块） */
export function tiptapJsonToMarkdown(doc: JSONContent | null | undefined): string {
  if (!doc || !Array.isArray(doc.content)) return "";
  const blocks = doc.content.map((child) => renderBlockNode(child)).filter((s) => s.trim().length > 0);
  return blocks.join("\n\n");
}

/** 去除预览卡片中的原始 Markdown 强调符号（如 **...**），保持摘录侧栏清爽 */
export function stripInlineMarkdown(text: string): string {
  return (text || "")
    .replace(/\*\*([^*]+)\*\*/g, "$1")
    .replace(/__([^_]+)__/g, "$1")
    .replace(/~~([^~]+)~~/g, "$1")
    .replace(/==([^=]+)==/g, "$1")
    .replace(/`([^`]+)`/g, "$1")
    .trim();
}

/** 统计中英混排字数（每个汉字计 1，连续英文/数字词计 1） */
export function countNotebookWords(text: string): number {
  const s = (text || "").trim();
  if (!s) return 0;
  const cjk = s.match(/[\u4e00-\u9fff\u3400-\u4dbf\uf900-\ufaff]/g)?.length ?? 0;
  const nonCjk = s
    .replace(/[\u4e00-\u9fff\u3400-\u4dbf\uf900-\ufaff]/g, " ")
    .split(/\s+/)
    .filter((tok) => /[a-zA-Z0-9]/.test(tok)).length;
  return cjk + nonCjk;
}

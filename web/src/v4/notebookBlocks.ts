import type { BBoxRect, HighlightColor } from "./types";

export interface TextBlock {
  id: string;
  kind: "text";
  text: string;
}

export interface QuoteBlock {
  id: string;
  kind: "quote";
  paperId: string;
  title: string;
  page: number;
  color: HighlightColor;
  quote: string;
  note: string;
  sourceLabel?: string;
  bbox?: BBoxRect[];
}

export type NotebookBlock = TextBlock | QuoteBlock;

let _uid = 0;
function nextBlockId(prefix: string): string {
  _uid += 1;
  return `${prefix}_${_uid}_${Math.random().toString(36).slice(2, 6)}`;
}

const QUOTE_BLOCK_RE = /:::quote(\{[^\n]*\})\r?\n([\s\S]*?)\r?\n:::/g;

/** 将 Markdown 文档拆成有序的「文本段落块」与「结构化原文摘录卡块」，实现无损双向读写。 */
export function parseNotebookMarkdown(markdown: string): NotebookBlock[] {
  const src = markdown || "";
  const blocks: NotebookBlock[] = [];
  let cursor = 0;

  for (const match of src.matchAll(QUOTE_BLOCK_RE)) {
    const idx = match.index ?? 0;
    const before = src.slice(cursor, idx).replace(/^\n+|\n+$/g, "");
    if (before) {
      blocks.push({ id: nextBlockId("txt"), kind: "text", text: before });
    }
    let meta: Record<string, unknown> = {};
    try {
      meta = JSON.parse(match[1]);
    } catch {
      meta = {};
    }
    const rawColor = String(meta.color || "yellow");
    const color: HighlightColor = rawColor === "blue" || rawColor === "red" ? rawColor : "yellow";
    blocks.push({
      id: nextBlockId("qt"),
      kind: "quote",
      paperId: String(meta.paperId || ""),
      title: String(meta.title || ""),
      page: Number(meta.page) || 1,
      color,
      quote: (match[2] || "").trim(),
      note: String(meta.note || ""),
      sourceLabel: meta.sourceLabel ? String(meta.sourceLabel) : undefined,
      bbox: Array.isArray(meta.bbox) ? (meta.bbox as BBoxRect[]) : undefined,
    });
    cursor = idx + match[0].length;
  }

  const tail = src.slice(cursor).replace(/^\n+|\n+$/g, "");
  if (tail || blocks.length === 0) {
    blocks.push({ id: nextBlockId("txt"), kind: "text", text: tail });
  } else if (blocks[blocks.length - 1].kind === "quote") {
    // 末尾始终留一个空白段落方便继续打字
    blocks.push({ id: nextBlockId("txt"), kind: "text", text: "" });
  }

  return blocks;
}

export function serializeNotebookBlocks(blocks: NotebookBlock[]): string {
  const parts: string[] = [];
  for (const b of blocks) {
    if (b.kind === "text") {
      if (b.text.trim()) parts.push(b.text.replace(/^\n+|\n+$/g, ""));
    } else {
      const meta: Record<string, unknown> = {
        paperId: b.paperId,
        title: b.title,
        page: b.page,
        color: b.color,
        note: b.note,
      };
      if (b.sourceLabel) meta.sourceLabel = b.sourceLabel;
      if (b.bbox && b.bbox.length > 0) meta.bbox = b.bbox;
      parts.push(`:::quote${JSON.stringify(meta)}\n${b.quote.trim()}\n:::`);
    }
  }
  return parts.join("\n\n");
}

export function formatQuoteFence(item: {
  paperId?: string;
  title: string;
  page?: number;
  color?: HighlightColor;
  quote: string;
  note?: string;
  sourceLabel?: string;
  bbox?: BBoxRect[];
}): string {
  const meta: Record<string, unknown> = {
    paperId: item.paperId || "",
    title: item.title || "",
    page: item.page || 1,
    color: item.color || "yellow",
    note: item.note || "",
  };
  if (item.sourceLabel) meta.sourceLabel = item.sourceLabel;
  if (item.bbox && item.bbox.length > 0) meta.bbox = item.bbox;
  return `:::quote${JSON.stringify(meta)}\n${item.quote.trim()}\n:::`;
}

export function appendQuoteToMarkdown(
  markdown: string,
  item: {
    paperId?: string;
    title: string;
    page?: number;
    color?: HighlightColor;
    quote: string;
    note?: string;
    sourceLabel?: string;
    bbox?: BBoxRect[];
  },
): string {
  const fence = formatQuoteFence(item);
  const trimmed = (markdown || "").trimEnd();
  return trimmed ? `${trimmed}\n\n${fence}\n` : `${fence}\n`;
}

import { useMemo } from "react";
import katex from "katex";
import { marked } from "marked";
import type { CitationItem } from "../types";

marked.setOptions({
  gfm: true,
  breaks: true,
});

function escapeHtml(raw: string): string {
  return raw
    .replace(/&/g, "&amp;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;")
    .replace(/'/g, "&#39;");
}

/** 轻量安全清洗：剔除危险原始标签、内联事件属性与 javascript: 协议，保留 Markdown 与 KaTeX 渲染结构。 */
function sanitizeHtml(html: string): string {
  return html
    .replace(/<\s*(script|iframe|object|embed|style|form|meta|link|base)\b[^>]*>[\s\S]*?<\s*\/\s*\1\s*>/gi, "")
    .replace(/<\s*(script|iframe|object|embed|style|form|meta|link|base)\b[^>]*\/?>/gi, "")
    .replace(/\son[a-z]+\s*=\s*(?:"[^"]*"|'[^']*'|[^\s>]+)/gi, "")
    .replace(/(href|src)\s*=\s*(["'])\s*(?:javascript|vbscript|data:text\/html)[^"']*\2/gi, '$1="#"');
}

function renderWithMathAndCitations(
  markdown: string,
  citations: CitationItem[],
  enablePageRefLinks: boolean,
): string {
  if (!markdown) return "";

  // 1) 提取代码块保护起来，避免误把代码里的 $ 或 [1] 当公式/引用
  const codeSlots: string[] = [];
  let src = markdown.replace(/```[\s\S]*?```|`[^`\n]+`/g, (m) => {
    const idx = codeSlots.length;
    codeSlots.push(m);
    return `@@CODE_SLOT_${idx}@@`;
  });

  // 2) 提取并渲染块级公式 $$...$$ 与 \[...\]
  const mathSlots: string[] = [];
  const putMath = (expr: string, displayMode: boolean) => {
    const idx = mathSlots.length;
    try {
      const rendered = katex.renderToString(expr.trim(), {
        displayMode,
        throwOnError: false,
        strict: false,
      });
      mathSlots.push(displayMode ? `<div class="my-2 overflow-x-auto">${rendered}</div>` : rendered);
    } catch {
      mathSlots.push(`<code>${escapeHtml(expr)}</code>`);
    }
    return `@@MATH_SLOT_${idx}@@`;
  };

  src = src.replace(/\$\$([\s\S]+?)\$\$/g, (_, expr) => putMath(expr, true));
  src = src.replace(/\\\[([\s\S]+?)\\\]/g, (_, expr) => putMath(expr, true));
  // 行内公式 $...$（排除价格如 $100）与 \(...\)
  src = src.replace(/\\\((.+?)\\\)/g, (_, expr) => putMath(expr, false));
  src = src.replace(/(?<!\\)\$(?!\s)([^$\n]+?)(?<!\s)\$/g, (full, expr: string) => {
    if (/^\d+(?:\.\d+)?$/.test(expr.trim())) return full;
    return putMath(expr, false);
  });

  // 3) 还原代码块交给 marked 正常渲染
  src = src.replace(/@@CODE_SLOT_(\d+)@@/g, (_, i) => codeSlots[Number(i)] || "");

  let html = sanitizeHtml(String(marked.parse(src)));

  // 4) 还原 KaTeX HTML
  html = html.replace(/@@MATH_SLOT_(\d+)@@/g, (_, i) => mathSlots[Number(i)] || "");

  // 5) 将 [1]、[1][2] 或 [1, 2] 替换为可点击的页码溯源角标按钮
  if (citations.length > 0) {
    const citeMap = new Map<number, CitationItem>();
    for (const c of citations) citeMap.set(c.n, c);
    html = html.replace(/\[(\d{1,2}(?:\s*[,，]\s*\d{1,2})*)\](?!\()/g, (match, groupStr: string) => {
      const nums = groupStr
        .split(/[,，]/)
        .map((s) => Number(s.trim()))
        .filter((n) => !Number.isNaN(n));
      if (nums.length === 0 || !nums.every((n) => citeMap.has(n))) return match;
      return nums
        .map((n) => {
          const cite = citeMap.get(n)!;
          const tip = escapeHtml(
            cite.kind === "notebook"
              ? `${cite.title}${cite.section ? ` · ${cite.section}` : ""}`
              : `${cite.title} · 第 ${cite.page} 页${cite.section ? ` (${cite.section})` : ""}`,
          );
          return `<button type="button" class="v4-cite-pill" data-cite-n="${n}" title="${tip}">${n}</button>`;
        })
        .join("");
    });
  }

  // 7) 成稿预览中的（《论文名》, p.N）、（论文名, p.N）与表格单元格 [p.N] 页码溯源跳转
  if (enablePageRefLinks) {
    html = html.replace(
      /[（(]\s*(?:《([^》<>]{2,140})》|([^()（）<>]{3,140}?))\s*[,，]\s*p\.?\s*(\d{1,3})\s*[)）]/gi,
      (full, bracketTitle: string | undefined, plainTitle: string | undefined, pageStr: string) => {
        const rawTitle = (bracketTitle || plainTitle || "").trim();
        if (!rawTitle) return full;
        const safeTitle = escapeHtml(rawTitle);
        const pageNum = Number(pageStr) || 1;
        return `<button type="button" class="v4-cite-pill" style="border-radius:6px;padding:0 6px;height:1.35rem;font-weight:500" data-ref-title="${safeTitle}" data-ref-page="${pageNum}" title="跳转至《${safeTitle}》第 ${pageNum} 页">《${safeTitle.slice(0, 26)}${safeTitle.length > 26 ? "…" : ""}》p.${pageNum}</button>`;
      },
    );
    html = html.replace(
      /\[p\.?\s*(\d{1,3})\](?!\()/gi,
      (_, pageStr: string) => {
        const pageNum = Number(pageStr) || 1;
        return `<button type="button" class="v4-cite-pill" style="border-radius:6px;padding:0 5px;height:1.25rem;font-weight:500" data-ref-page="${pageNum}" title="跳转至对应论文第 ${pageNum} 页">p.${pageNum}</button>`;
      },
    );
  }

  return html;
}

export default function RichMarkdown({
  content,
  citations = [],
  onCiteClick,
  onPageRefClick,
  className = "",
}: {
  content: string;
  citations?: CitationItem[];
  onCiteClick?: (cite: CitationItem) => void;
  onPageRefClick?: (paperTitle: string, page: number) => void;
  className?: string;
}) {
  const html = useMemo(
    () => renderWithMathAndCitations(content, citations, Boolean(onPageRefClick)),
    [content, citations, onPageRefClick],
  );

  const handleClick = (e: React.MouseEvent<HTMLDivElement>) => {
    const el = e.target as HTMLElement;
    const citeBtn = el.closest<HTMLButtonElement>("[data-cite-n]");
    if (citeBtn && onCiteClick) {
      const n = Number(citeBtn.dataset.citeN);
      const cite = citations.find((c) => c.n === n);
      if (cite) {
        e.preventDefault();
        onCiteClick(cite);
      }
      return;
    }
    const refBtn = el.closest<HTMLButtonElement>("[data-ref-page]");
    if (refBtn && onPageRefClick) {
      let title = (refBtn.dataset.refTitle || "").trim();
      const page = Number(refBtn.dataset.refPage || "1") || 1;
      if (!title) {
        const rowFirstCell = refBtn.closest("tr")?.querySelector("td");
        if (rowFirstCell?.textContent?.trim()) {
          title = rowFirstCell.textContent.trim();
        } else {
          let cur: Element | null = refBtn.closest("p, li, blockquote, div");
          while (cur && !title) {
            let prev = cur.previousElementSibling;
            while (prev) {
              if (/^H[234]$/.test(prev.tagName) && prev.textContent?.trim()) {
                title = prev.textContent.trim();
                break;
              }
              prev = prev.previousElementSibling;
            }
            cur = cur.parentElement;
          }
        }
      }
      if (title) {
        e.preventDefault();
        onPageRefClick(title, page);
      }
    }
  };

  return (
    <div
      className={`v4-prose ${className}`}
      onClick={handleClick}
      dangerouslySetInnerHTML={{ __html: html }}
    />
  );
}

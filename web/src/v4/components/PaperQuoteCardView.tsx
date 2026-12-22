import { useContext, useEffect, useRef, useState } from "react";
import { NodeViewWrapper, type ReactNodeViewProps } from "@tiptap/react";
import { ExternalLink, X } from "lucide-react";
import type { PaperQuoteAttrs } from "../notebookMarkdown";
import type { HighlightColor } from "../types";
import { PaperQuoteContext } from "./paperQuoteNode";

const BORDER_COLOR: Record<HighlightColor, string> = {
  yellow: "var(--hl-yellow-border)",
  blue: "var(--hl-blue-border)",
  red: "var(--hl-red-border)",
};

export default function PaperQuoteCardView(props: ReactNodeViewProps) {
  const { node, updateAttributes, deleteNode, selected } = props;
  const attrs = node.attrs as PaperQuoteAttrs;
  const { onOpenReader, projectId } = useContext(PaperQuoteContext);

  const [editingNote, setEditingNote] = useState<string | null>(null);
  const composingRef = useRef(false);
  const textareaRef = useRef<HTMLTextAreaElement>(null);

  const displayNote = editingNote !== null ? editingNote : attrs.note || "";
  const color: HighlightColor = attrs.color === "blue" || attrs.color === "red" ? attrs.color : "yellow";
  const canJump = Boolean(attrs.paperId);
  const titleStr = attrs.title || "";
  const shortTitle = titleStr.length > 38 ? `${titleStr.slice(0, 38)}…` : titleStr;

  useEffect(() => {
    const el = textareaRef.current;
    if (!el) return;
    const adjustHeight = () => {
      if (el.clientWidth === 0) return;
      el.style.height = "auto";
      el.style.height = `${Math.max(el.scrollHeight, 24)}px`;
    };
    adjustHeight();
    if (typeof ResizeObserver === "undefined") return;
    const ro = new ResizeObserver(() => adjustHeight());
    ro.observe(el);
    return () => ro.disconnect();
  }, [displayNote]);

  const handleJump = () => {
    if (!attrs.paperId) return;
    onOpenReader({
      paperId: attrs.paperId,
      page: attrs.page || 1,
      quote: attrs.quote,
      bbox: attrs.bbox,
      paperTitle: attrs.title || undefined,
      projectId: projectId || null,
      nonce: Date.now(),
    });
  };

  return (
    <NodeViewWrapper
      as="div"
      data-paper-quote="true"
      className={`group pd-quote-card space-y-2 select-none transition-shadow ${
        selected ? "ring-2 ring-[var(--accent)]/40" : ""
      }`}
      style={{ borderLeftColor: BORDER_COLOR[color] }}
      contentEditable={false}
    >
      <div
        className="pd-quote-text leading-relaxed italic whitespace-pre-wrap select-text"
        style={{ color: "var(--ink-primary)" }}
      >
        “{attrs.quote}”
      </div>

      <textarea
        ref={textareaRef}
        value={displayNote}
        rows={1}
        placeholder="补充批注或思考…"
        onFocus={() => setEditingNote(attrs.note || "")}
        onCompositionStart={() => {
          composingRef.current = true;
        }}
        onCompositionEnd={(e) => {
          composingRef.current = false;
          const next = e.currentTarget.value;
          setEditingNote(next);
          updateAttributes({ note: next });
        }}
        onChange={(e) => {
          const next = e.target.value;
          setEditingNote(next);
          if (!composingRef.current) {
            updateAttributes({ note: next });
          }
        }}
        onBlur={(e) => {
          const next = e.currentTarget.value;
          if (next !== (attrs.note || "")) {
            updateAttributes({ note: next });
          }
          setEditingNote(null);
        }}
        className="w-full bg-transparent text-[12.5px] leading-relaxed outline-none resize-none overflow-hidden py-0.5 select-text pd-text-cursor"
        style={{ color: "var(--ink-secondary)" }}
      />

      <div className="flex items-center justify-between gap-2 pt-0.5 text-[11px]" style={{ color: "var(--ink-muted)" }}>
        {canJump ? (
          <button
            type="button"
            onClick={handleJump}
            className="v4-cite-pill !h-auto !py-0.5 !px-2 !m-0 gap-1"
            title={`打开《${titleStr}》第 ${attrs.page || 1} 页`}
          >
            <span>
              {shortTitle || "原文"} · p.{attrs.page || 1}
            </span>
            <ExternalLink className="w-2.5 h-2.5 shrink-0" />
          </button>
        ) : (
          <span className="truncate">{attrs.sourceLabel || titleStr || "笔记摘录"}</span>
        )}

        <button
          type="button"
          onClick={() => deleteNode()}
          className="opacity-0 group-hover:opacity-100 p-1 rounded hover:bg-rose-500/10 text-rose-500 cursor-pointer transition-opacity shrink-0"
          title="移除摘录卡片"
        >
          <X className="w-3.5 h-3.5" />
        </button>
      </div>
    </NodeViewWrapper>
  );
}

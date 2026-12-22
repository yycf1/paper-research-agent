import { createContext } from "react";
import { mergeAttributes, Node } from "@tiptap/core";
import { ReactNodeViewRenderer } from "@tiptap/react";
import type { PaperQuoteAttrs } from "../notebookMarkdown";
import type { BBoxRect, HighlightColor, ReaderJumpTarget } from "../types";
import PaperQuoteCardView from "./PaperQuoteCardView";

export interface PaperQuoteContextValue {
  onOpenReader: (target: ReaderJumpTarget) => void;
  projectId: string | null;
}

export const PaperQuoteContext = createContext<PaperQuoteContextValue>({
  onOpenReader: () => {},
  projectId: null,
});

declare module "@tiptap/core" {
  interface Commands<ReturnType> {
    paperQuote: {
      insertPaperQuote: (attrs: PaperQuoteAttrs) => ReturnType;
    };
  }
}

export const PaperQuoteNode = Node.create({
  name: "paperQuote",
  group: "block",
  atom: true,
  selectable: true,
  draggable: true,

  addAttributes() {
    return {
      paperId: { default: "" },
      title: { default: "" },
      page: { default: 1 },
      color: { default: "yellow" as HighlightColor },
      quote: { default: "" },
      note: { default: "" },
      sourceLabel: { default: undefined as string | undefined },
      bbox: { default: undefined as BBoxRect[] | undefined },
    };
  },

  parseHTML() {
    return [
      {
        tag: 'div[data-paper-quote="true"]',
        getAttrs: (el) => {
          if (!(el instanceof HTMLElement)) return false;
          const raw = el.getAttribute("data-quote-payload");
          if (!raw) return {};
          try {
            const parsed = JSON.parse(raw) as Partial<PaperQuoteAttrs>;
            return {
              paperId: parsed.paperId || "",
              title: parsed.title || "",
              page: Number(parsed.page) || 1,
              color: parsed.color === "blue" || parsed.color === "red" ? parsed.color : "yellow",
              quote: parsed.quote || "",
              note: parsed.note || "",
              sourceLabel: parsed.sourceLabel || undefined,
              bbox: Array.isArray(parsed.bbox) ? parsed.bbox : undefined,
            };
          } catch {
            return {};
          }
        },
      },
    ];
  },

  renderHTML({ node, HTMLAttributes }) {
    return [
      "div",
      mergeAttributes(HTMLAttributes, {
        "data-paper-quote": "true",
        "data-quote-payload": JSON.stringify(node.attrs),
      }),
    ];
  },

  addCommands() {
    return {
      insertPaperQuote:
        (attrs) =>
        ({ commands }) => {
          return commands.insertContent([
            { type: this.name, attrs },
            { type: "paragraph" },
          ]);
        },
    };
  },

  addNodeView() {
    return ReactNodeViewRenderer(PaperQuoteCardView, {
      stopEvent: ({ event }) => {
        const target = event.target as HTMLElement | null;
        if (!target) return false;
        return Boolean(target.closest("textarea, input, button"));
      },
      ignoreMutation: () => true,
    });
  },
});

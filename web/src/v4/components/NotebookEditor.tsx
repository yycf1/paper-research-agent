import {
  useCallback,
  useEffect,
  useImperativeHandle,
  useMemo,
  useRef,
  useState,
  type ReactNode,
  type RefObject,
} from "react";
import { EditorContent, useEditor, useEditorState, type Editor } from "@tiptap/react";
import StarterKit from "@tiptap/starter-kit";
import { Placeholder } from "@tiptap/extensions";
import Highlight from "@tiptap/extension-highlight";
import { TaskItem, TaskList } from "@tiptap/extension-list";
import { TableKit } from "@tiptap/extension-table";
import {
  Bold,
  Check,
  Code,
  Code2,
  Heading1,
  Heading2,
  Heading3,
  Highlighter,
  Italic,
  Link2,
  List,
  ListChecks,
  ListOrdered,
  Minus,
  Pilcrow,
  Quote,
  Redo2,
  Strikethrough,
  Table as TableIcon,
  Trash2,
  Underline as UnderlineIcon,
  Undo2,
  Unlink,
} from "lucide-react";
import {
  countNotebookWords,
  markdownToTiptapHtml,
  tiptapJsonToMarkdown,
  type PaperQuoteAttrs,
} from "../notebookMarkdown";
import type { ReaderJumpTarget } from "../types";
import { PaperQuoteContext, PaperQuoteNode } from "./paperQuoteNode";

export interface NotebookEditorHandle {
  insertPaperQuote: (attrs: PaperQuoteAttrs) => void;
  focusEnd: () => void;
}

interface SlashItem {
  id: string;
  label: string;
  desc: string;
  keywords: string[];
  icon: ReactNode;
  run: (editor: Editor, range: { from: number; to: number }) => void;
}

interface SlashMenuState {
  query: string;
  from: number;
  to: number;
  x: number;
  y: number;
  selectedIndex: number;
}

interface BubbleMenuState {
  x: number;
  y: number;
}

const SLASH_ITEMS: SlashItem[] = [
  {
    id: "h1",
    label: "一级标题",
    desc: "大章节标题",
    keywords: ["h1", "heading1", "biaoti", "标题", "一级", "#"],
    icon: <Heading1 className="w-4 h-4" />,
    run: (ed, range) => ed.chain().focus().deleteRange(range).setHeading({ level: 1 }).run(),
  },
  {
    id: "h2",
    label: "二级标题",
    desc: "小节标题",
    keywords: ["h2", "heading2", "biaoti", "标题", "二级", "##"],
    icon: <Heading2 className="w-4 h-4" />,
    run: (ed, range) => ed.chain().focus().deleteRange(range).setHeading({ level: 2 }).run(),
  },
  {
    id: "h3",
    label: "三级标题",
    desc: "子主题标题",
    keywords: ["h3", "heading3", "biaoti", "标题", "三级", "###"],
    icon: <Heading3 className="w-4 h-4" />,
    run: (ed, range) => ed.chain().focus().deleteRange(range).setHeading({ level: 3 }).run(),
  },
  {
    id: "ul",
    label: "无序列表",
    desc: "要点条列",
    keywords: ["ul", "bullet", "list", "liebiao", "无序", "列表", "-"],
    icon: <List className="w-4 h-4" />,
    run: (ed, range) => ed.chain().focus().deleteRange(range).toggleBulletList().run(),
  },
  {
    id: "ol",
    label: "有序列表",
    desc: "编号步骤",
    keywords: ["ol", "ordered", "number", "youxu", "有序", "编号", "1."],
    icon: <ListOrdered className="w-4 h-4" />,
    run: (ed, range) => ed.chain().focus().deleteRange(range).toggleOrderedList().run(),
  },
  {
    id: "todo",
    label: "待办清单",
    desc: "可勾选任务项",
    keywords: ["todo", "task", "check", "daiban", "待办", "清单", "复选"],
    icon: <ListChecks className="w-4 h-4" />,
    run: (ed, range) => ed.chain().focus().deleteRange(range).toggleTaskList().run(),
  },
  {
    id: "quote",
    label: "引用块",
    desc: "摘录或重点评注",
    keywords: ["quote", "blockquote", "yinyong", "引用", ">"],
    icon: <Quote className="w-4 h-4" />,
    run: (ed, range) => ed.chain().focus().deleteRange(range).toggleBlockquote().run(),
  },
  {
    id: "code",
    label: "代码块",
    desc: "代码或公式片段",
    keywords: ["code", "codeblock", "daima", "代码", "```"],
    icon: <Code2 className="w-4 h-4" />,
    run: (ed, range) => ed.chain().focus().deleteRange(range).toggleCodeBlock().run(),
  },
  {
    id: "table",
    label: "表格",
    desc: "插入 3×3 对比表",
    keywords: ["table", "biaoge", "表格", "对比"],
    icon: <TableIcon className="w-4 h-4" />,
    run: (ed, range) =>
      ed.chain().focus().deleteRange(range).insertTable({ rows: 3, cols: 3, withHeaderRow: true }).run(),
  },
  {
    id: "hr",
    label: "分割线",
    desc: "分隔不同部分",
    keywords: ["hr", "divider", "line", "fengexian", "分割线", "---"],
    icon: <Minus className="w-4 h-4" />,
    run: (ed, range) => ed.chain().focus().deleteRange(range).setHorizontalRule().run(),
  },
  {
    id: "text",
    label: "普通正文",
    desc: "恢复标准段落",
    keywords: ["text", "p", "paragraph", "zhengwen", "正文", "段落"],
    icon: <Pilcrow className="w-4 h-4" />,
    run: (ed, range) => ed.chain().focus().deleteRange(range).setParagraph().run(),
  },
];

function filterSlashItems(query: string): SlashItem[] {
  const q = query.trim().toLowerCase();
  if (!q) return SLASH_ITEMS;
  return SLASH_ITEMS.filter(
    (item) =>
      item.label.toLowerCase().includes(q) ||
      item.desc.toLowerCase().includes(q) ||
      item.keywords.some((kw) => kw.includes(q)),
  );
}

function ToolbarBtn({
  active,
  disabled,
  compact,
  title,
  onClick,
  children,
}: {
  active?: boolean;
  disabled?: boolean;
  compact?: boolean;
  title: string;
  onClick: () => void;
  children: ReactNode;
}) {
  return (
    <button
      type="button"
      title={title}
      disabled={disabled}
      onMouseDown={(e) => e.preventDefault()}
      onClick={onClick}
      className={`${
        compact ? "h-[25px] w-[25px]" : "h-[26px] w-[26px]"
      } rounded-md inline-flex items-center justify-center transition-colors cursor-pointer pd-row-hover disabled:opacity-30 disabled:cursor-not-allowed shrink-0`}
      style={{
        background: active ? "var(--bg-active)" : undefined,
        color: active ? "var(--ink-primary)" : "var(--ink-secondary)",
      }}
    >
      {children}
    </button>
  );
}

function ToolbarDivider() {
  return <span className="w-px h-3.5 mx-0.5 shrink-0" style={{ background: "var(--border-strong)" }} />;
}

function NotebookToolbar({
  editor,
  compact,
  onPromptLink,
}: {
  editor: Editor | null;
  compact: boolean;
  onPromptLink: () => void;
}) {
  const state = useEditorState({
    editor,
    selector: (ctx) => {
      const ed = ctx.editor;
      if (!ed) {
        return {
          canUndo: false,
          canRedo: false,
          h1: false,
          h2: false,
          h3: false,
          bold: false,
          italic: false,
          underline: false,
          strike: false,
          highlight: false,
          code: false,
          link: false,
          ul: false,
          ol: false,
          task: false,
          quote: false,
          codeBlock: false,
          inTable: false,
        };
      }
      return {
        canUndo: ed.can().undo(),
        canRedo: ed.can().redo(),
        h1: ed.isActive("heading", { level: 1 }),
        h2: ed.isActive("heading", { level: 2 }),
        h3: ed.isActive("heading", { level: 3 }),
        bold: ed.isActive("bold"),
        italic: ed.isActive("italic"),
        underline: ed.isActive("underline"),
        strike: ed.isActive("strike"),
        highlight: ed.isActive("highlight"),
        code: ed.isActive("code"),
        link: ed.isActive("link"),
        ul: ed.isActive("bulletList"),
        ol: ed.isActive("orderedList"),
        task: ed.isActive("taskList"),
        quote: ed.isActive("blockquote"),
        codeBlock: ed.isActive("codeBlock"),
        inTable: ed.isActive("table"),
      };
    },
  });

  if (!editor || !state) return null;

  return (
    <div
      className={`${
        compact ? "h-9 px-2" : "h-10 px-3 sm:px-4"
      } border-b flex items-center gap-0.5 shrink-0 overflow-x-auto whitespace-nowrap select-none`}
      style={{ borderColor: "var(--border-subtle)", background: "var(--bg-surface)" }}
    >
      <ToolbarBtn compact={compact} title="撤销 (Ctrl+Z)" disabled={!state.canUndo} onClick={() => editor.chain().focus().undo().run()}>
        <Undo2 className="w-3.5 h-3.5" />
      </ToolbarBtn>
      <ToolbarBtn compact={compact} title="重做 (Ctrl+Shift+Z)" disabled={!state.canRedo} onClick={() => editor.chain().focus().redo().run()}>
        <Redo2 className="w-3.5 h-3.5" />
      </ToolbarBtn>

      <ToolbarDivider />

      {!compact && (
        <ToolbarBtn
          title="一级标题 (# )"
          active={state.h1}
          onClick={() => editor.chain().focus().toggleHeading({ level: 1 }).run()}
        >
          <Heading1 className="w-3.5 h-3.5" />
        </ToolbarBtn>
      )}
      <ToolbarBtn
        compact={compact}
        title="二级标题 (## )"
        active={state.h2}
        onClick={() => editor.chain().focus().toggleHeading({ level: 2 }).run()}
      >
        <Heading2 className="w-3.5 h-3.5" />
      </ToolbarBtn>
      <ToolbarBtn
        compact={compact}
        title="三级标题 (### )"
        active={state.h3}
        onClick={() => editor.chain().focus().toggleHeading({ level: 3 }).run()}
      >
        <Heading3 className="w-3.5 h-3.5" />
      </ToolbarBtn>

      <ToolbarDivider />

      <ToolbarBtn compact={compact} title="加粗 (Ctrl+B)" active={state.bold} onClick={() => editor.chain().focus().toggleBold().run()}>
        <Bold className="w-3.5 h-3.5" />
      </ToolbarBtn>
      <ToolbarBtn compact={compact} title="斜体 (Ctrl+I)" active={state.italic} onClick={() => editor.chain().focus().toggleItalic().run()}>
        <Italic className="w-3.5 h-3.5" />
      </ToolbarBtn>
      {!compact && (
        <ToolbarBtn
          title="下划线 (Ctrl+U)"
          active={state.underline}
          onClick={() => editor.chain().focus().toggleUnderline().run()}
        >
          <UnderlineIcon className="w-3.5 h-3.5" />
        </ToolbarBtn>
      )}
      {!compact && (
        <ToolbarBtn
          title="删除线"
          active={state.strike}
          onClick={() => editor.chain().focus().toggleStrike().run()}
        >
          <Strikethrough className="w-3.5 h-3.5" />
        </ToolbarBtn>
      )}
      <ToolbarBtn
        compact={compact}
        title="荧光高亮"
        active={state.highlight}
        onClick={() => editor.chain().focus().toggleHighlight().run()}
      >
        <Highlighter className="w-3.5 h-3.5" />
      </ToolbarBtn>
      <ToolbarBtn compact={compact} title="行内代码" active={state.code} onClick={() => editor.chain().focus().toggleCode().run()}>
        <Code className="w-3.5 h-3.5" />
      </ToolbarBtn>
      {!compact && (
        <ToolbarBtn title={state.link ? "编辑或移除链接" : "添加链接"} active={state.link} onClick={onPromptLink}>
          <Link2 className="w-3.5 h-3.5" />
        </ToolbarBtn>
      )}

      <ToolbarDivider />

      <ToolbarBtn
        compact={compact}
        title="无序列表 (- )"
        active={state.ul}
        onClick={() => editor.chain().focus().toggleBulletList().run()}
      >
        <List className="w-3.5 h-3.5" />
      </ToolbarBtn>
      <ToolbarBtn
        compact={compact}
        title="有序列表 (1. )"
        active={state.ol}
        onClick={() => editor.chain().focus().toggleOrderedList().run()}
      >
        <ListOrdered className="w-3.5 h-3.5" />
      </ToolbarBtn>
      <ToolbarBtn
        compact={compact}
        title="待办清单 (- [ ] )"
        active={state.task}
        onClick={() => editor.chain().focus().toggleTaskList().run()}
      >
        <ListChecks className="w-3.5 h-3.5" />
      </ToolbarBtn>

      <ToolbarDivider />

      <ToolbarBtn
        compact={compact}
        title="引用块 (> )"
        active={state.quote}
        onClick={() => editor.chain().focus().toggleBlockquote().run()}
      >
        <Quote className="w-3.5 h-3.5" />
      </ToolbarBtn>
      {!compact && (
        <ToolbarBtn
          title="代码块 (```)"
          active={state.codeBlock}
          onClick={() => editor.chain().focus().toggleCodeBlock().run()}
        >
          <Code2 className="w-3.5 h-3.5" />
        </ToolbarBtn>
      )}
      <ToolbarBtn
        compact={compact}
        title="插入 3×3 表格"
        active={state.inTable}
        onClick={() => editor.chain().focus().insertTable({ rows: 3, cols: 3, withHeaderRow: true }).run()}
      >
        <TableIcon className="w-3.5 h-3.5" />
      </ToolbarBtn>
      {!compact && (
        <ToolbarBtn title="分割线 (---)" onClick={() => editor.chain().focus().setHorizontalRule().run()}>
          <Minus className="w-3.5 h-3.5" />
        </ToolbarBtn>
      )}

      {state.inTable && (
        <>
          <ToolbarDivider />
          <div className="inline-flex items-center gap-0.5 text-[11px]" style={{ color: "var(--ink-secondary)" }}>
            <button
              type="button"
              onMouseDown={(e) => e.preventDefault()}
              onClick={() => editor.chain().focus().addRowAfter().run()}
              className="px-1.5 py-0.5 rounded pd-row-hover cursor-pointer"
              title="下方插入行"
            >
              +行
            </button>
            <button
              type="button"
              onMouseDown={(e) => e.preventDefault()}
              onClick={() => editor.chain().focus().deleteRow().run()}
              className="px-1.5 py-0.5 rounded pd-row-hover cursor-pointer"
              title="删除当前行"
            >
              -行
            </button>
            <button
              type="button"
              onMouseDown={(e) => e.preventDefault()}
              onClick={() => editor.chain().focus().addColumnAfter().run()}
              className="px-1.5 py-0.5 rounded pd-row-hover cursor-pointer"
              title="右侧插入列"
            >
              +列
            </button>
            <button
              type="button"
              onMouseDown={(e) => e.preventDefault()}
              onClick={() => editor.chain().focus().deleteColumn().run()}
              className="px-1.5 py-0.5 rounded pd-row-hover cursor-pointer"
              title="删除当前列"
            >
              -列
            </button>
            <button
              type="button"
              onMouseDown={(e) => e.preventDefault()}
              onClick={() => editor.chain().focus().deleteTable().run()}
              className="p-1 rounded hover:bg-rose-500/10 text-rose-500 cursor-pointer"
              title="删除表格"
            >
              <Trash2 className="w-3 h-3" />
            </button>
          </div>
        </>
      )}
    </div>
  );
}

function SelectionBubbleMenu({
  editor,
  position,
  linkMode,
  linkInput,
  onLinkInputChange,
  onStartLinkMode,
  onApplyLink,
  onCancelLink,
  onUnsetLink,
}: {
  editor: Editor;
  position: BubbleMenuState;
  linkMode: boolean;
  linkInput: string;
  onLinkInputChange: (v: string) => void;
  onStartLinkMode: () => void;
  onApplyLink: () => void;
  onCancelLink: () => void;
  onUnsetLink: () => void;
}) {
  const active = useEditorState({
    editor,
    selector: (ctx) => ({
      bold: ctx.editor.isActive("bold"),
      italic: ctx.editor.isActive("italic"),
      underline: ctx.editor.isActive("underline"),
      strike: ctx.editor.isActive("strike"),
      highlight: ctx.editor.isActive("highlight"),
      code: ctx.editor.isActive("code"),
      link: ctx.editor.isActive("link"),
    }),
  });

  return (
    <div
      onMouseDown={(e) => {
        if (!(e.target instanceof HTMLInputElement)) e.preventDefault();
      }}
      className="v4-fade-in fixed z-50 -translate-x-1/2 -translate-y-full rounded-xl bg-zinc-900 text-white shadow-xl px-1.5 py-1 flex items-center gap-0.5 text-xs"
      style={{ left: position.x, top: position.y }}
    >
      {linkMode ? (
        <div className="flex items-center gap-1 px-1">
          <input
            autoFocus
            value={linkInput}
            onChange={(e) => onLinkInputChange(e.target.value)}
            onKeyDown={(e) => {
              if (e.key === "Enter") {
                e.preventDefault();
                onApplyLink();
              } else if (e.key === "Escape") {
                onCancelLink();
              }
            }}
            placeholder="https://..."
            className="w-44 bg-white/10 text-white placeholder:text-zinc-400 px-2 py-0.5 rounded text-xs outline-none"
          />
          <button
            type="button"
            onClick={onApplyLink}
            className="p-1 rounded hover:bg-white/15 cursor-pointer"
            title="确认链接"
          >
            <Check className="w-3.5 h-3.5" />
          </button>
          {active.link && (
            <button
              type="button"
              onClick={onUnsetLink}
              className="p-1 rounded hover:bg-white/15 text-rose-300 cursor-pointer"
              title="移除链接"
            >
              <Unlink className="w-3.5 h-3.5" />
            </button>
          )}
        </div>
      ) : (
        <>
          <button
            type="button"
            onClick={() => editor.chain().focus().toggleBold().run()}
            className={`p-1.5 rounded-lg hover:bg-white/15 cursor-pointer ${active.bold ? "bg-white/20" : ""}`}
            title="加粗"
          >
            <Bold className="w-3.5 h-3.5" />
          </button>
          <button
            type="button"
            onClick={() => editor.chain().focus().toggleItalic().run()}
            className={`p-1.5 rounded-lg hover:bg-white/15 cursor-pointer ${active.italic ? "bg-white/20" : ""}`}
            title="斜体"
          >
            <Italic className="w-3.5 h-3.5" />
          </button>
          <button
            type="button"
            onClick={() => editor.chain().focus().toggleUnderline().run()}
            className={`p-1.5 rounded-lg hover:bg-white/15 cursor-pointer ${active.underline ? "bg-white/20" : ""}`}
            title="下划线"
          >
            <UnderlineIcon className="w-3.5 h-3.5" />
          </button>
          <button
            type="button"
            onClick={() => editor.chain().focus().toggleStrike().run()}
            className={`p-1.5 rounded-lg hover:bg-white/15 cursor-pointer ${active.strike ? "bg-white/20" : ""}`}
            title="删除线"
          >
            <Strikethrough className="w-3.5 h-3.5" />
          </button>
          <button
            type="button"
            onClick={() => editor.chain().focus().toggleHighlight().run()}
            className={`p-1.5 rounded-lg hover:bg-white/15 cursor-pointer ${active.highlight ? "bg-amber-400/30 text-amber-200" : ""}`}
            title="荧光高亮"
          >
            <Highlighter className="w-3.5 h-3.5" />
          </button>
          <button
            type="button"
            onClick={() => editor.chain().focus().toggleCode().run()}
            className={`p-1.5 rounded-lg hover:bg-white/15 cursor-pointer ${active.code ? "bg-white/20" : ""}`}
            title="行内代码"
          >
            <Code className="w-3.5 h-3.5" />
          </button>
          <span className="w-px h-3.5 mx-0.5 bg-white/20" />
          <button
            type="button"
            onClick={onStartLinkMode}
            className={`p-1.5 rounded-lg hover:bg-white/15 cursor-pointer ${active.link ? "bg-white/20 text-sky-300" : ""}`}
            title="添加链接"
          >
            <Link2 className="w-3.5 h-3.5" />
          </button>
        </>
      )}
    </div>
  );
}

export default function NotebookEditor({
  docId,
  content,
  externalSyncKey,
  onChange,
  onOpenReader,
  compact = false,
  projectId = null,
  headerSlot,
  onWordCountChange,
  editorRef,
}: {
  docId: string;
  content: string;
  externalSyncKey: string;
  onChange: (nextMarkdown: string) => void;
  onOpenReader: (target: ReaderJumpTarget) => void;
  compact?: boolean;
  projectId?: string | null;
  headerSlot?: ReactNode;
  onWordCountChange?: (count: number) => void;
  editorRef?: RefObject<NotebookEditorHandle | null>;
}) {
  const onChangeRef = useRef(onChange);
  const onWordCountRef = useRef(onWordCountChange);

  useEffect(() => {
    onChangeRef.current = onChange;
  }, [onChange]);
  useEffect(() => {
    onWordCountRef.current = onWordCountChange;
  }, [onWordCountChange]);

  const lastSyncedKeyRef = useRef<string>(`${docId}::${externalSyncKey}`);
  const lastEmittedMarkdownRef = useRef<string>(content);

  const [slashMenu, setSlashMenu] = useState<SlashMenuState | null>(null);
  const slashMenuRef = useRef<SlashMenuState | null>(null);

  const [bubbleMenu, setBubbleMenu] = useState<BubbleMenuState | null>(null);
  const [linkMode, setLinkMode] = useState(false);
  const [linkInput, setLinkInput] = useState("");
  const linkModeRef = useRef(false);
  const isPointerDownRef = useRef(false);
  const pointerDownPosRef = useRef<{ x: number; y: number; onBackdrop: boolean } | null>(null);
  const bubbleRef = useRef<HTMLDivElement>(null);

  const updateSlashMenu = useCallback((next: SlashMenuState | null) => {
    slashMenuRef.current = next;
    setSlashMenu(next);
  }, []);

  const executeSlashItem = useCallback(
    (ed: Editor, item: SlashItem, state: SlashMenuState) => {
      updateSlashMenu(null);
      item.run(ed, { from: state.from, to: state.to });
      updateSlashMenu(null);
    },
    [updateSlashMenu],
  );

  const extensions = useMemo(
    () => [
      StarterKit.configure({
        heading: { levels: [1, 2, 3] },
        link: {
          openOnClick: false,
          autolink: true,
          HTMLAttributes: {
            rel: "noopener noreferrer",
            target: "_blank",
          },
        },
        trailingNode: {
          node: "paragraph",
          notAfter: ["paragraph"],
        },
      }),
      Highlight.configure({ multicolor: false }),
      TaskList,
      TaskItem.configure({ nested: true }),
      TableKit.configure({
        table: {
          resizable: false,
        },
      }),
      Placeholder.configure({
        placeholder: compact
          ? "输入笔记内容，键入 / 打开格式菜单…"
          : "输入内容，键入 / 插入标题、清单或表格…",
      }),
      PaperQuoteNode,
    ],
    [compact],
  );

  const [initialHtml] = useState(() => markdownToTiptapHtml(content));

  const editor = useEditor({
    immediatelyRender: true,
    extensions,
    content: initialHtml,
    editorProps: {
      attributes: {
        class: `pd-tiptap ${compact ? "pd-tiptap-compact" : ""}`,
        spellcheck: "false",
      },
      handleKeyDown: (_view, event) => {
        const cur = slashMenuRef.current;
        if (!cur) return false;
        const items = filterSlashItems(cur.query);
        if (event.key === "Escape") {
          event.preventDefault();
          updateSlashMenu(null);
          return true;
        }
        if (items.length === 0) return false;
        if (event.key === "ArrowDown") {
          event.preventDefault();
          updateSlashMenu({ ...cur, selectedIndex: (cur.selectedIndex + 1) % items.length });
          return true;
        }
        if (event.key === "ArrowUp") {
          event.preventDefault();
          updateSlashMenu({ ...cur, selectedIndex: (cur.selectedIndex - 1 + items.length) % items.length });
          return true;
        }
        if (event.key === "Enter" || event.key === "Tab") {
          event.preventDefault();
          const chosen = items[cur.selectedIndex] || items[0];
          if (chosen && editorInstanceRef.current) {
            executeSlashItem(editorInstanceRef.current, chosen, cur);
          }
          return true;
        }
        return false;
      },
    },
    onUpdate: ({ editor: ed }) => {
      const md = tiptapJsonToMarkdown(ed.getJSON());
      lastEmittedMarkdownRef.current = md;
      onChangeRef.current(md);
      onWordCountRef.current?.(countNotebookWords(ed.getText()));
    },
  });

  const editorInstanceRef = useRef<Editor | null>(null);
  useEffect(() => {
    editorInstanceRef.current = editor;
    if (editor) {
      onWordCountRef.current?.(countNotebookWords(editor.getText()));
    }
  }, [editor]);

  const quoteCtx = useMemo(() => ({ onOpenReader, projectId }), [onOpenReader, projectId]);

  // 仅在切换文档或收到明确外部变更（+ 插入摘录 / AI 串联成稿 / 跨视图同步）时才回灌 Tiptap，本地打字永不触发 setContent
  useEffect(() => {
    if (!editor) return;
    const syncKey = `${docId}::${externalSyncKey}`;
    if (syncKey === lastSyncedKeyRef.current) return;
    lastSyncedKeyRef.current = syncKey;

    if (content === lastEmittedMarkdownRef.current) return;
    lastEmittedMarkdownRef.current = content;
    editor.commands.setContent(markdownToTiptapHtml(content), { emitUpdate: false });
    onWordCountRef.current?.(countNotebookWords(editor.getText()));
  }, [editor, docId, externalSyncKey, content]);

  // 监听光标选区，驱动 `/` 斜杠菜单与选区浮动 BubbleMenu
  useEffect(() => {
    if (!editor) return;

    const refreshBubble = () => {
      if (isPointerDownRef.current) return;
      const { state, view } = editor;
      const { selection } = state;
      // 2) 选中文字浮动工具条（排除空选区、代码块、摘录卡片 NodeSelection，且绝不在鼠标拖拽过程中弹出遮挡选区）
      const isNodeSel = "node" in selection && Boolean((selection as { node?: unknown }).node);
      if (!selection.empty && !isNodeSel && !editor.isActive("codeBlock")) {
        try {
          const domSel = window.getSelection();
          const rangeRect =
            domSel && domSel.rangeCount > 0 && !domSel.isCollapsed
              ? domSel.getRangeAt(0).getBoundingClientRect()
              : null;
          let midX: number;
          let topY: number;
          if (rangeRect && (rangeRect.width > 0 || rangeRect.height > 0)) {
            midX = rangeRect.left + rangeRect.width / 2;
            topY = rangeRect.top;
          } else {
            const start = view.coordsAtPos(selection.from);
            const end = view.coordsAtPos(selection.to);
            midX = (start.left + end.right) / 2;
            topY = Math.min(start.top, end.top);
          }
          const x = Math.max(150, Math.min(window.innerWidth - 150, midX));
          const y = Math.max(56, topY - 10);
          setBubbleMenu({ x, y });
        } catch {
          setBubbleMenu(null);
        }
      } else if (!linkModeRef.current) {
        setBubbleMenu(null);
      }
    };

    const refreshMenus = () => {
      const { state, view } = editor;
      const { selection } = state;

      // 1) `/` 斜杠命令检测（仅在折叠光标且非代码块内触发）
      if (selection.empty && !editor.isActive("codeBlock")) {
        const { $from } = selection;
        const parentStart = $from.start();
        const textBefore = state.doc.textBetween(parentStart, selection.from, "\n", "\0");
        const match = textBefore.match(/(?:^|\s)\/([^\s/]*)$/);
        if (match) {
          const query = match[1] || "";
          const slashOffset = match[0].indexOf("/");
          const from = parentStart + (match.index ?? 0) + slashOffset;
          const to = selection.from;
          try {
            const coords = view.coordsAtPos(selection.from);
            const x = Math.max(16, Math.min(window.innerWidth - 256, coords.left));
            const y = Math.min(window.innerHeight - 280, coords.bottom + 6);
            const prev = slashMenuRef.current;
            const nextItems = filterSlashItems(query);
            const nextIdx = prev && prev.query === query ? Math.min(prev.selectedIndex, Math.max(0, nextItems.length - 1)) : 0;
            updateSlashMenu({ query, from, to, x, y, selectedIndex: nextIdx });
          } catch {
            updateSlashMenu(null);
          }
        } else if (slashMenuRef.current) {
          updateSlashMenu(null);
        }
      } else if (slashMenuRef.current) {
        updateSlashMenu(null);
      }

      refreshBubble();
    };

    const handlePointerDown = (e: PointerEvent) => {
      if (e.button !== 0) return;
      // 点击浮条内部按钮时不隐藏浮条
      if (bubbleRef.current && e.target instanceof globalThis.Node && bubbleRef.current.contains(e.target)) {
        return;
      }
      isPointerDownRef.current = true;
      if (!linkModeRef.current) {
        setBubbleMenu(null);
      }
    };

    const handlePointerUp = () => {
      if (!isPointerDownRef.current) return;
      isPointerDownRef.current = false;
      window.requestAnimationFrame(() => {
        if (!editor.isDestroyed) refreshBubble();
      });
    };

    const handleBlur = () => {
      window.setTimeout(() => {
        if (!linkModeRef.current && !editor.isFocused) {
          updateSlashMenu(null);
          setBubbleMenu(null);
        }
      }, 140);
    };

    editor.on("selectionUpdate", refreshMenus);
    editor.on("update", refreshMenus);
    editor.on("blur", handleBlur);
    window.addEventListener("pointerdown", handlePointerDown, true);
    window.addEventListener("pointerup", handlePointerUp, true);
    window.addEventListener("pointercancel", handlePointerUp, true);
    return () => {
      editor.off("selectionUpdate", refreshMenus);
      editor.off("update", refreshMenus);
      editor.off("blur", handleBlur);
      window.removeEventListener("pointerdown", handlePointerDown, true);
      window.removeEventListener("pointerup", handlePointerUp, true);
      window.removeEventListener("pointercancel", handlePointerUp, true);
    };
  }, [editor, updateSlashMenu]);

  useImperativeHandle(
    editorRef,
    () => ({
      insertPaperQuote: (attrs: PaperQuoteAttrs) => {
        if (!editor) return;
        const endPos = editor.state.doc.content.size;
        editor.chain().focus().insertContentAt(endPos, [{ type: "paperQuote", attrs }, { type: "paragraph" }]).run();
      },
      focusEnd: () => {
        editor?.chain().focus("end").run();
      },
    }),
    [editor],
  );

  const openLinkPrompt = useCallback(() => {
    if (!editor) return;
    const currentHref = String(editor.getAttributes("link").href || "");
    const next = window.prompt("输入链接地址（留空则取消链接）：", currentHref || "https://");
    if (next === null) return;
    const clean = next.trim();
    if (!clean) {
      editor.chain().focus().unsetLink().run();
    } else {
      const normalized = /^https?:\/\//i.test(clean) || clean.startsWith("mailto:") ? clean : `https://${clean}`;
      editor.chain().focus().extendMarkRange("link").setLink({ href: normalized }).run();
    }
  }, [editor]);

  const applyBubbleLink = () => {
    if (!editor) return;
    const clean = linkInput.trim();
    if (!clean) {
      editor.chain().focus().unsetLink().run();
    } else {
      const normalized = /^https?:\/\//i.test(clean) || clean.startsWith("mailto:") ? clean : `https://${clean}`;
      editor.chain().focus().extendMarkRange("link").setLink({ href: normalized }).run();
    }
    linkModeRef.current = false;
    setLinkMode(false);
    setBubbleMenu(null);
  };

  const slashItems = slashMenu ? filterSlashItems(slashMenu.query) : [];

  return (
    <div className={`flex-1 min-h-0 flex flex-col relative ${compact ? "pd-editor-compact" : ""}`}>
      <NotebookToolbar editor={editor} compact={compact} onPromptLink={openLinkPrompt} />

      <div
        className="flex-1 overflow-y-auto flex flex-col"
        onMouseDown={(e) => {
          pointerDownPosRef.current = {
            x: e.clientX,
            y: e.clientY,
            onBackdrop: e.target === e.currentTarget,
          };
        }}
        onClick={(e) => {
          // 仅在「原地轻点」正文下方空白区域且当前没有拖动选区时才聚焦到文末，绝不吞掉左右划选
          const start = pointerDownPosRef.current;
          pointerDownPosRef.current = null;
          if (!start || !start.onBackdrop || e.target !== e.currentTarget) return;
          if (Math.hypot(e.clientX - start.x, e.clientY - start.y) > 5) return;
          const sel = window.getSelection();
          if (sel && !sel.isCollapsed) return;
          editor?.chain().focus("end").run();
        }}
      >
        {headerSlot && (
          <div className={compact ? "px-4 pt-3.5 pb-1 space-y-2 shrink-0" : "pd-paper-col pt-7 pb-3 space-y-3 shrink-0"}>
            {headerSlot}
          </div>
        )}
        <PaperQuoteContext.Provider value={quoteCtx}>
          <EditorContent editor={editor} className="flex-1 flex flex-col" />
        </PaperQuoteContext.Provider>
      </div>

      {/* 选区浮动排版条（BubbleMenu，仅在鼠标松开后显示，不打断划选） */}
      {editor && bubbleMenu && (
        <div ref={bubbleRef}>
          <SelectionBubbleMenu
            editor={editor}
            position={bubbleMenu}
            linkMode={linkMode}
            linkInput={linkInput}
            onLinkInputChange={setLinkInput}
            onStartLinkMode={() => {
              setLinkInput(String(editor.getAttributes("link").href || ""));
              linkModeRef.current = true;
              setLinkMode(true);
            }}
            onApplyLink={applyBubbleLink}
            onCancelLink={() => {
              linkModeRef.current = false;
              setLinkMode(false);
              editor.commands.focus();
            }}
            onUnsetLink={() => {
              editor.chain().focus().unsetLink().run();
              linkModeRef.current = false;
              setLinkMode(false);
            }}
          />
        </div>
      )}

      {/* Notion 式 `/` 斜杠命令面板 */}
      {editor && slashMenu && slashItems.length > 0 && (
        <div
          data-slash-menu="true"
          onMouseDown={(e) => {
            e.preventDefault();
            e.stopPropagation();
          }}
          className="v4-float v4-fade-in fixed z-50 w-60 max-h-64 overflow-y-auto rounded-xl p-1.5 text-xs"
          style={{ left: slashMenu.x, top: slashMenu.y }}
        >
          <div className="px-2 py-1 text-[10.5px] font-medium" style={{ color: "var(--ink-muted)" }}>
            插入模块
          </div>
          {slashItems.map((item, idx) => {
            const active = idx === slashMenu.selectedIndex;
            return (
              <button
                key={item.id}
                type="button"
                onMouseEnter={() => updateSlashMenu({ ...slashMenu, selectedIndex: idx })}
                onClick={(e) => {
                  e.preventDefault();
                  e.stopPropagation();
                  executeSlashItem(editor, item, slashMenu);
                }}
                className="w-full px-2 py-1.5 rounded-lg flex items-center gap-2.5 text-left cursor-pointer transition-colors"
                style={{
                  background: active ? "var(--bg-active)" : undefined,
                  color: "var(--ink-primary)",
                }}
              >
                <span
                  className="w-7 h-7 rounded-lg border flex items-center justify-center shrink-0"
                  style={{ borderColor: "var(--border-subtle)", background: "var(--bg-canvas)", color: "var(--ink-secondary)" }}
                >
                  {item.icon}
                </span>
                <span className="min-w-0 flex-1">
                  <span className="block font-medium text-[12.5px] leading-tight">{item.label}</span>
                  <span className="block text-[11px] truncate mt-0.5" style={{ color: "var(--ink-muted)" }}>
                    {item.desc}
                  </span>
                </span>
              </button>
            );
          })}
        </div>
      )}
    </div>
  );
}

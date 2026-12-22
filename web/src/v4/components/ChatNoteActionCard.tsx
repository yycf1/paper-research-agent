import { useState } from "react";
import { ArrowUpRight, Check, FilePenLine, FilePlus2, Loader2, Undo2 } from "lucide-react";
import { v4Api } from "../api";
import type { NoteActionItem } from "../types";

const MODE_LABEL: Record<string, string> = {
  create: "新建笔记",
  append: "文末追加",
  replace_section: "局部改写",
  replace: "全文重构",
};

export default function ChatNoteActionCard({
  action,
  compact = false,
  onOpenNotebook,
  onUndone,
}: {
  action: NoteActionItem;
  compact?: boolean;
  onOpenNotebook?: (notebookId: string) => void;
  onUndone?: (action: NoteActionItem) => void;
}) {
  const [undoing, setUndoing] = useState(false);
  const [undone, setUndone] = useState(false);
  const [error, setError] = useState("");

  const isCreate = action.op === "create";
  const canUndo =
    !undone &&
    (isCreate || (typeof action.previous_content === "string" && typeof action.previous_title === "string"));

  const handleUndo = async () => {
    if (!canUndo || undoing) return;
    setUndoing(true);
    setError("");
    try {
      if (isCreate) {
        await v4Api.deleteNotebook(action.notebook_id);
      } else {
        await v4Api.saveNotebook({
          id: action.notebook_id,
          title: action.previous_title || action.title,
          content: action.previous_content || "",
          project_id: action.project_id || null,
          paper_id: action.paper_id || null,
        });
      }
      setUndone(true);
      onUndone?.(action);
    } catch (err) {
      setError(err instanceof Error ? err.message : "撤销失败");
    } finally {
      setUndoing(false);
    }
  };

  return (
    <div className="v4-surface rounded-xl p-3.5 space-y-2.5 text-xs">
      <div className="flex items-start justify-between gap-2.5">
        <div className="flex items-start gap-2.5 min-w-0">
          <div
            className="w-7 h-7 rounded-lg flex items-center justify-center shrink-0 mt-0.5"
            style={{
              background: undone
                ? "var(--bg-subtle)"
                : isCreate
                  ? "rgba(16, 185, 129, 0.12)"
                  : "var(--accent-soft)",
              color: undone ? "var(--ink-muted)" : isCreate ? "#059669" : "var(--accent)",
            }}
          >
            {isCreate ? <FilePlus2 className="w-3.5 h-3.5" /> : <FilePenLine className="w-3.5 h-3.5" />}
          </div>
          <div className="min-w-0 space-y-0.5">
            <div className="flex items-center gap-1.5 flex-wrap">
              <span className="font-semibold text-[13px] truncate max-w-[260px]">{action.title}</span>
              <span
                className="px-1.5 py-0.5 rounded text-[10.5px] font-medium"
                style={{ background: "var(--bg-subtle)", color: "var(--ink-secondary)" }}
              >
                {undone ? (isCreate ? "已撤销创建" : "已恢复原稿") : MODE_LABEL[action.mode] || (isCreate ? "新建笔记" : "更新笔记")}
              </span>
              {!undone && action.char_count > 0 && (
                <span className="text-[11px] tabular-nums" style={{ color: "var(--ink-muted)" }}>
                  {action.char_count} 字
                </span>
              )}
            </div>
            {action.summary && !undone && (
              <p className="text-[12px] leading-relaxed" style={{ color: "var(--ink-secondary)" }}>
                {action.summary}
              </p>
            )}
          </div>
        </div>
      </div>

      {!undone && !compact && action.headings && action.headings.length > 0 && (
        <div className="flex flex-wrap gap-1.5 pl-9">
          {action.headings.slice(0, 5).map((h, i) => (
            <span
              key={`${h}-${i}`}
              className="px-2 py-0.5 rounded-md text-[11px] border"
              style={{
                background: "var(--bg-canvas)",
                borderColor: "var(--border-subtle)",
                color: "var(--ink-secondary)",
              }}
            >
              {h}
            </span>
          ))}
        </div>
      )}

      {error && <div className="pl-9 text-[11.5px] text-rose-600">{error}</div>}

      <div className="flex items-center justify-between gap-2 pl-9 pt-0.5">
        <div className="flex items-center gap-2">
          {!undone && onOpenNotebook && (
            <button
              type="button"
              onClick={() => onOpenNotebook(action.notebook_id)}
              className="pd-btn-primary inline-flex items-center gap-1 px-2.5 py-1 rounded-lg text-[11.5px] font-medium"
            >
              打开笔记
              <ArrowUpRight className="w-3 h-3" />
            </button>
          )}
          {canUndo && (
            <button
              type="button"
              onClick={() => void handleUndo()}
              disabled={undoing}
              className="inline-flex items-center gap-1 px-2.5 py-1 rounded-lg border text-[11.5px] cursor-pointer pd-row-hover disabled:opacity-50"
              style={{ borderColor: "var(--border-strong)", color: "var(--ink-secondary)" }}
            >
              {undoing ? <Loader2 className="w-3 h-3 animate-spin" /> : <Undo2 className="w-3 h-3" />}
              {isCreate ? "撤销创建" : "撤销修改"}
            </button>
          )}
          {undone && (
            <span className="inline-flex items-center gap-1 text-[11.5px]" style={{ color: "var(--ink-muted)" }}>
              <Check className="w-3 h-3 text-emerald-600" />
              {isCreate ? "已删除该新建笔记" : "已恢复修改前的笔记内容"}
            </span>
          )}
        </div>
      </div>
    </div>
  );
}

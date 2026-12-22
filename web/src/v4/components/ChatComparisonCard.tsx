import { AlertTriangle, FileText, Plus, Table2 } from "lucide-react";
import type { ProjectComparison, ReaderJumpTarget } from "../types";

function escapePipe(text: string): string {
  return text.replace(/\|/g, "\\|").replace(/\r?\n/g, " ").trim();
}

function comparisonToMarkdown(comparison: ProjectComparison): string {
  const cols = comparison.columns || [];
  const header = ["论文", ...cols.map((c) => escapePipe(c.label))];
  const sep = header.map(() => "---");
  const lines = [
    `### ${comparison.title || "跨篇论文对比"}`,
    "",
    `| ${header.join(" | ")} |`,
    `| ${sep.join(" | ")} |`,
  ];
  for (const row of comparison.rows || []) {
    const paperLabel = `《${escapePipe(row.title)}》${row.year ? ` (${row.year})` : ""}`;
    const cells = cols.map((col) => {
      const cell = row.cells?.[col.key];
      if (!cell?.text) return "—";
      const pageTag = cell.citations?.[0]?.page ? ` (p.${cell.citations[0].page})` : "";
      return escapePipe(cell.text) + pageTag;
    });
    lines.push(`| ${[paperLabel, ...cells].join(" | ")} |`);
  }
  if (comparison.warnings?.length) {
    lines.push("");
    for (const w of comparison.warnings) {
      lines.push(`> 提醒：${w}`);
    }
  }
  return lines.join("\n");
}

export default function ChatComparisonCard({
  comparison,
  projectId,
  compact = false,
  onJumpToCitation,
  onPinToNotebook,
}: {
  comparison: ProjectComparison;
  projectId?: string | null;
  compact?: boolean;
  onJumpToCitation: (target: ReaderJumpTarget) => void;
  onPinToNotebook?: (markdown: string, title: string) => void;
}) {
  const cols = comparison.columns || [];
  const rows = comparison.rows || [];
  if (rows.length === 0 || cols.length === 0) return null;

  return (
    <div
      className="rounded-xl border overflow-hidden"
      style={{ background: "var(--bg-surface)", borderColor: "var(--border-subtle)" }}
    >
      <div
        className="px-3.5 py-2.5 border-b flex items-center justify-between gap-2"
        style={{ borderColor: "var(--border-subtle)", background: "var(--bg-subtle)" }}
      >
        <div className="flex items-center gap-2 min-w-0">
          <Table2 className="w-3.5 h-3.5 shrink-0" style={{ color: "var(--accent)" }} />
          <span className={`font-medium truncate ${compact ? "text-xs" : "text-[13px]"}`}>
            {comparison.title || "跨篇对比表"}
          </span>
          <span className="text-[11px] shrink-0" style={{ color: "var(--ink-muted)" }}>
            {rows.length} 篇
          </span>
        </div>
        {onPinToNotebook && (
          <button
            type="button"
            onClick={() => onPinToNotebook(comparisonToMarkdown(comparison), comparison.title || "跨篇对比表")}
            className="inline-flex items-center gap-1 px-2 py-1 rounded-lg border text-[11px] pd-row-hover cursor-pointer shrink-0"
            style={{ background: "var(--bg-surface)", borderColor: "var(--border-subtle)", color: "var(--ink-secondary)" }}
          >
            <Plus className="w-3 h-3" />
            存入研究笔记
          </button>
        )}
      </div>

      <div className="overflow-x-auto">
        <table className={`w-full border-collapse text-left ${compact ? "text-[11.5px]" : "text-xs"}`}>
          <thead>
            <tr style={{ background: "var(--bg-subtle)" }}>
              <th
                className="px-3 py-2 font-medium border-b min-w-[150px] max-w-[200px]"
                style={{ borderColor: "var(--border-subtle)", color: "var(--ink-secondary)" }}
              >
                论文
              </th>
              {cols.map((col) => (
                <th
                  key={col.key}
                  className="px-3 py-2 font-medium border-b min-w-[160px]"
                  style={{ borderColor: "var(--border-subtle)", color: "var(--ink-secondary)" }}
                >
                  {col.label}
                </th>
              ))}
            </tr>
          </thead>
          <tbody>
            {rows.map((row) => (
              <tr key={row.paper_id} className="align-top border-b last:border-b-0" style={{ borderColor: "var(--border-subtle)" }}>
                <td className="px-3 py-2.5 font-medium">
                  <button
                    type="button"
                    onClick={() =>
                      onJumpToCitation({
                        paperId: row.paper_id,
                        paperTitle: row.title,
                        page: 1,
                        projectId,
                        nonce: Date.now(),
                      })
                    }
                    className="inline-flex items-start gap-1 text-left hover:underline cursor-pointer"
                    style={{ color: "var(--ink-primary)" }}
                    title={`打开《${row.title}》`}
                  >
                    <FileText className="w-3 h-3 mt-0.5 shrink-0 opacity-60" />
                    <span className="line-clamp-3 leading-snug">
                      {row.title}
                      {row.year ? <span className="ml-1 font-normal opacity-60">({row.year})</span> : null}
                    </span>
                  </button>
                </td>
                {cols.map((col) => {
                  const cell = row.cells?.[col.key];
                  return (
                    <td key={col.key} className="px-3 py-2.5 leading-relaxed" style={{ color: "var(--ink-secondary)" }}>
                      <span>{cell?.text || "—"}</span>
                      {cell?.citations && cell.citations.length > 0 && (
                        <span className="inline-flex flex-wrap items-center gap-1 ml-1 align-baseline">
                          {cell.citations.map((cite, idx) => (
                            <button
                              key={`${row.paper_id}-${col.key}-${idx}`}
                              type="button"
                              onClick={() =>
                                onJumpToCitation({
                                  paperId: cite.paper_id || row.paper_id,
                                  paperTitle: cite.title || row.title,
                                  page: cite.page || 1,
                                  quote: cite.quote,
                                  bbox: cite.bbox,
                                  projectId,
                                  nonce: Date.now(),
                                })
                              }
                              className="v4-cite-pill"
                              style={{ borderRadius: "5px", padding: "0 5px", height: "1.2rem", fontSize: "10.5px" }}
                              title={cite.quote ? `${cite.quote} (p.${cite.page})` : `跳转至第 ${cite.page} 页`}
                            >
                              p.{cite.page}
                            </button>
                          ))}
                        </span>
                      )}
                    </td>
                  );
                })}
              </tr>
            ))}
          </tbody>
        </table>
      </div>

      {comparison.warnings && comparison.warnings.length > 0 && (
        <div
          className="px-3.5 py-2 border-t flex items-start gap-2 text-[11.5px] leading-relaxed"
          style={{
            borderColor: "var(--border-subtle)",
            background: "var(--hl-yellow)",
            color: "var(--ink-secondary)",
          }}
        >
          <AlertTriangle className="w-3.5 h-3.5 shrink-0 mt-0.5 text-amber-600 dark:text-amber-400" />
          <div className="space-y-0.5">
            {comparison.warnings.map((w, i) => (
              <div key={i}>{w}</div>
            ))}
          </div>
        </div>
      )}
    </div>
  );
}

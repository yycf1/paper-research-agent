import { useState } from "react";
import { Check, ChevronDown, ChevronUp, Loader2, Plus, Search } from "lucide-react";
import { v4Api } from "../api";
import type { DiscoveryCandidate, DiscoveryResult } from "../types";

const SOURCE_LABEL: Record<string, string> = {
  openalex: "OpenAlex",
  semanticscholar: "Semantic Scholar",
  crossref: "Crossref",
  dblp: "DBLP",
  arxiv: "arXiv",
  huggingface: "HF Papers",
  europepmc: "Europe PMC",
  core: "CORE",
};

export default function ChatDiscoveryCard({
  discovery,
  projectId,
  projectName,
  onPapersIngested,
}: {
  discovery: DiscoveryResult;
  projectId?: string | null;
  projectName?: string | null;
  onPapersIngested?: () => void;
}) {
  const [addedIds, setAddedIds] = useState<Record<string, boolean>>({});
  const [addingId, setAddingId] = useState<string | null>(null);
  const [addingAll, setAddingAll] = useState(false);
  const [expanded, setExpanded] = useState(false);
  const [errorMsg, setErrorMsg] = useState("");

  const candidates = discovery.candidates || [];
  if (candidates.length === 0) return null;

  const visible = expanded ? candidates : candidates.slice(0, 5);
  const isAlreadyAdded = (c: DiscoveryCandidate) => Boolean(addedIds[c.source_id] || c.duplicate_of || c.in_project);
  const unadded = candidates.filter((c) => !isAlreadyAdded(c));

  const addOne = async (c: DiscoveryCandidate) => {
    if (addingId || addingAll || isAlreadyAdded(c)) return;
    setAddingId(c.source_id);
    setErrorMsg("");
    try {
      await v4Api.ingestToLibrary([c], projectId || null, true);
      setAddedIds((prev) => ({ ...prev, [c.source_id]: true }));
      onPapersIngested?.();
    } catch (err) {
      setErrorMsg(err instanceof Error ? err.message : "加入失败");
    } finally {
      setAddingId(null);
    }
  };

  const addBatch = async () => {
    if (addingAll || unadded.length === 0) return;
    setAddingAll(true);
    setErrorMsg("");
    try {
      const batch = unadded.slice(0, 10);
      await v4Api.ingestToLibrary(batch, projectId || null, true);
      setAddedIds((prev) => {
        const next = { ...prev };
        for (const c of batch) next[c.source_id] = true;
        return next;
      });
      onPapersIngested?.();
    } catch (err) {
      setErrorMsg(err instanceof Error ? err.message : "批量加入失败");
    } finally {
      setAddingAll(false);
    }
  };

  const actionLabel = projectName ? `加入「${projectName}」` : "加入文献库";

  return (
    <div
      className="rounded-xl border overflow-hidden"
      style={{ background: "var(--bg-surface)", borderColor: "var(--border-subtle)" }}
    >
      <div
        className="px-3.5 py-2.5 border-b flex flex-wrap items-center justify-between gap-2"
        style={{ borderColor: "var(--border-subtle)", background: "var(--bg-subtle)" }}
      >
        <div className="flex items-center gap-2 min-w-0">
          <Search className="w-3.5 h-3.5 shrink-0" style={{ color: "var(--accent)" }} />
          <span className="text-[13px] font-medium">候选论文（{candidates.length}）</span>
          {discovery.queries && discovery.queries.length > 0 && (
            <span className="text-[11px] truncate hidden sm:inline" style={{ color: "var(--ink-muted)" }}>
              {discovery.queries.slice(0, 2).join(" · ")}
            </span>
          )}
        </div>
        {unadded.length > 1 && (
          <button
            type="button"
            disabled={addingAll}
            onClick={() => void addBatch()}
            className="inline-flex items-center gap-1 px-2 py-1 rounded-lg border text-[11px] pd-row-hover cursor-pointer shrink-0 disabled:opacity-50"
            style={{ background: "var(--bg-surface)", borderColor: "var(--border-subtle)", color: "var(--ink-secondary)" }}
          >
            {addingAll ? <Loader2 className="w-3 h-3 animate-spin" /> : <Plus className="w-3 h-3" />}
            一键加入前 {Math.min(unadded.length, 10)} 篇
          </button>
        )}
      </div>

      {errorMsg && (
        <div className="px-3.5 py-1.5 text-[11px] text-rose-600 dark:text-rose-400 border-b" style={{ borderColor: "var(--border-subtle)" }}>
          {errorMsg}
        </div>
      )}

      <div className="divide-y" style={{ borderColor: "var(--border-subtle)" }}>
        {visible.map((c) => {
          const added = isAlreadyAdded(c);
          const busy = addingId === c.source_id;
          return (
            <div key={c.source_id} className="px-3.5 py-2.5 flex items-start justify-between gap-3">
              <div className="min-w-0 flex-1 space-y-1">
                <div className="flex items-baseline gap-1.5">
                  <span
                    className="text-[10.5px] font-semibold px-1.5 py-0.5 rounded shrink-0 tabular-nums"
                    style={{ background: "var(--bg-subtle)", color: "var(--ink-secondary)" }}
                    title="相关性评分"
                  >
                    {c.score}/10
                  </span>
                  <span className="text-xs font-medium leading-snug">{c.title}</span>
                </div>
                <div className="flex flex-wrap items-center gap-x-2 gap-y-0.5 text-[11px]" style={{ color: "var(--ink-muted)" }}>
                  {c.year && <span>{c.year}</span>}
                  {c.authors?.length > 0 && (
                    <span className="truncate max-w-[220px]">
                      {c.authors.slice(0, 2).join(", ")}
                      {c.authors.length > 2 ? " et al." : ""}
                    </span>
                  )}
                  <span>{SOURCE_LABEL[c.source] || c.source}</span>
                  {c.citations != null && c.citations > 0 && <span>被引 {c.citations}</span>}
                  {c.has_pdf && (
                    <span className="text-emerald-600 dark:text-emerald-400 font-medium">PDF</span>
                  )}
                </div>
                {c.reason && (
                  <p className="text-[11.5px] leading-relaxed" style={{ color: "var(--ink-secondary)" }}>
                    {c.reason}
                  </p>
                )}
              </div>

              <button
                type="button"
                disabled={added || busy || addingAll}
                onClick={() => void addOne(c)}
                className={`inline-flex items-center gap-1 px-2.5 py-1 rounded-lg text-[11px] shrink-0 transition-colors ${
                  added ? "opacity-65 cursor-default border" : "pd-btn-primary cursor-pointer"
                }`}
                style={added ? { borderColor: "var(--border-subtle)", color: "var(--ink-muted)" } : undefined}
              >
                {busy ? (
                  <Loader2 className="w-3 h-3 animate-spin" />
                ) : added ? (
                  <Check className="w-3 h-3" />
                ) : (
                  <Plus className="w-3 h-3" />
                )}
                {added ? (c.duplicate_of && !addedIds[c.source_id] ? "已在库中" : "已加入") : actionLabel}
              </button>
            </div>
          );
        })}
      </div>

      {candidates.length > 5 && (
        <button
          type="button"
          onClick={() => setExpanded((v) => !v)}
          className="w-full py-2 border-t text-[11px] flex items-center justify-center gap-1 pd-row-hover cursor-pointer"
          style={{ borderColor: "var(--border-subtle)", color: "var(--ink-muted)" }}
        >
          {expanded ? (
            <>
              <ChevronUp className="w-3 h-3" />
              收起列表
            </>
          ) : (
            <>
              <ChevronDown className="w-3 h-3" />
              展开全部 {candidates.length} 篇候选
            </>
          )}
        </button>
      )}
    </div>
  );
}

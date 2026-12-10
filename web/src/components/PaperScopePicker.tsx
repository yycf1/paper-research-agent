import { useEffect, useLayoutEffect, useRef, useState } from "react";
import { api, type Paper } from "../api";
import { MAX_SCOPE_PAPERS, paperReadiness } from "../paperScope";

const PAGE_SIZE = 50;

function PaperResults({ query, fullText, selected, onToggle, onPapers, hidden }: {
  query: string; fullText: boolean; selected: string[];
  onToggle: (id: string) => void; onPapers: (papers: Paper[]) => void; hidden: boolean;
}) {
  const [result, setResult] = useState({ papers: [] as Paper[], offset: 0, total: 0 });
  const [offset, setOffset] = useState(0);
  const [retry, setRetry] = useState(0);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState("");
  useEffect(() => {
    let live = true;
    const timer = window.setTimeout(async () => {
      try {
        let next = offset;
        let total = 0;
        let matches: Paper[] = [];
        do {
          const page = await api.papers({ q: query, limit: PAGE_SIZE, offset: next });
          if (!live) return;
          total = page.total;
          next = page.papers.length ? next + page.papers.length : total;
          matches = fullText
            ? page.papers.filter(p => p.has_index && p.index_mode === "fulltext")
            : page.papers;
        } while (!matches.length && next < total);
        onPapers(matches);
        setResult(previous => ({ papers: [...previous.papers, ...matches], offset: next, total }));
      } catch {
        if (live) setError("论文列表加载失败。");
      } finally {
        if (live) setLoading(false);
      }
    }, offset ? 0 : 180);
    return () => { live = false; window.clearTimeout(timer); };
  }, [query, fullText, offset, retry, onPapers]);

  return <div className="paper-picker-results" aria-busy={loading} hidden={hidden}>
    {result.papers.map(paper => {
      const checked = selected.includes(paper.source_id);
      return <label className="paper-picker-row" key={paper.source_id}>
        <input type="checkbox" checked={checked} disabled={!checked && selected.length >= MAX_SCOPE_PAPERS}
          onChange={() => onToggle(paper.source_id)} />
        <span className="paper-picker-record">
          <strong>{paper.title}</strong>
          <span className="hint">{[paper.authors[0], paper.year].filter(Boolean).join(" · ")}</span>
        </span>
        <span className={paper.index_mode === "fulltext" ? "paper-state full" : "paper-state"}>
          {paperReadiness(paper)}
        </span>
      </label>;
    })}
    {loading && <p className="hint" role="status">正在查找论文…</p>}
    {error && <p className="hint" role="alert">{error} <button type="button" className="ghost sm"
      onClick={() => { setError(""); setLoading(true); setRetry(i => i + 1); }}>重试</button></p>}
    {!loading && !error && !result.papers.length && <p className="hint">没有符合条件的论文。</p>}
    {!loading && !error && result.offset < result.total && <button type="button" className="paper-picker-more"
      onClick={() => { setLoading(true); setOffset(result.offset); }}>加载更多论文</button>}
  </div>;
}

export default function PaperScopePicker({ ids, known, compare, onPapers, onApply, onCancel }: {
  ids: string[] | null; known: Record<string, Paper>; compare: boolean;
  onPapers: (papers: Paper[]) => void;
  onApply: (ids: string[] | null) => void; onCancel: () => void;
}) {
  const dialog = useRef<HTMLDialogElement>(null);
  const [selected, setSelected] = useState<string[]>(ids ?? []);
  const [query, setQuery] = useState("");
  const [fullText, setFullText] = useState(false);
  const [selectedOnly, setSelectedOnly] = useState(false);
  const min = compare ? 2 : 1;
  const toggle = (id: string) => setSelected(previous => previous.includes(id)
    ? previous.filter(value => value !== id)
    : previous.length < MAX_SCOPE_PAPERS ? [...previous, id] : previous);

  useLayoutEffect(() => {
    const box = dialog.current;
    if (box && !box.open) box.showModal();
  }, []);

  return <dialog ref={dialog} className="paper-picker" aria-labelledby="paper-picker-title"
    onCancel={event => { event.preventDefault(); onCancel(); }}>
    <div className="paper-picker-content">
      <header className="paper-picker-heading">
        <div><h2 id="paper-picker-title">选论文</h2><p className="hint">
          {compare ? "比较时选择 2–6 篇论文。" : "选择 1–6 篇论文，或向整个文献库提问。"}
        </p></div>
        <button type="button" className="ghost" onClick={onCancel}>取消</button>
      </header>
      <div className="paper-picker-tools">
        <input autoFocus type="search" aria-label="搜索论文" placeholder="搜索标题关键词、作者或 DOI"
          value={query} onChange={event => { setQuery(event.target.value); setSelectedOnly(false); }} />
        <div className="paper-picker-filters">
          <label><input type="checkbox" checked={fullText}
            onChange={event => { setFullText(event.target.checked); setSelectedOnly(false); }} /> 只看可引原文</label>
          <button type="button" className="ghost sm" aria-pressed={selectedOnly}
            onClick={() => setSelectedOnly(value => !value)}>{selectedOnly ? "返回搜索结果" : `查看已选（${selected.length}）`}</button>
        </div>
      </div>
      {selectedOnly && <div className="paper-picker-results">
        {!selected.length && <p className="hint">还没有选择论文。</p>}
        {selected.map(id => <div className="paper-picker-row" key={id}>
          <span className="paper-picker-record">
            <strong>{known[id]?.title ?? "论文记录暂不可用"}</strong>
            {known[id] && <span className="hint">{paperReadiness(known[id])}</span>}
          </span>
          <button type="button" className="ghost sm" aria-label={`移除 ${known[id]?.title ?? id}`}
            onClick={() => toggle(id)}>移除</button>
        </div>)}
      </div>}
      <PaperResults key={JSON.stringify([query.trim(), fullText])} query={query.trim()} fullText={fullText}
        hidden={selectedOnly} selected={selected} onToggle={toggle} onPapers={onPapers} />
      <footer className="paper-picker-footer">
        <span className="hint" role="status">已选 {selected.length} / {MAX_SCOPE_PAPERS} 篇</span>
        <button type="button" className="ghost" disabled={compare} onClick={() => onApply(null)}>使用整个文献库</button>
        <button type="button" className="primary" disabled={selected.length < min}
          onClick={() => onApply(selected)}>使用这 {selected.length} 篇</button>
      </footer>
    </div>
  </dialog>;
}

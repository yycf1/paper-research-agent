import { useEffect, useId, useRef, useState } from "react";
import { api, type SourceRef } from "../api";
import Markdown from "../md";

interface FileLink {
  url: string;
  label: string;
  pageUnavailable?: boolean;
}

type ResolveFile = (id: string, page?: number, version?: string) => Promise<FileLink | null>;

async function resolveLibraryFile(id: string, page?: number, version?: string) {
  const status = await api.originalFileStatus(id, version);
  if (!status.available) return null;
  const isPdf = status.file_type === "pdf";
  const jump = isPdf && status.matches_version ? page : undefined;
  return {
    url: api.originalFile(id, jump, jump ? version : undefined),
    label: isPdf ? (jump ? `打开 PDF 第 ${jump} 页` : "打开当前 PDF") : "下载当前原文件",
    pageUnavailable: !!page && !jump,
  };
}

const sourceLabel = (source: SourceRef) => source.kind === "note" ? "我的笔记" :
  source.kind === "abstract" ? "摘要" : source.kind === "fulltext" ? "论文全文" : "论文片段";

export default function CitedAnswer({ text, sources, onOpenDetail, showSources, resolveFile = resolveLibraryFile }: {
  text: string;
  sources: SourceRef[];
  onOpenDetail?: (id: string) => void;
  showSources?: boolean;
  resolveFile?: ResolveFile;
}) {
  const titleId = useId();
  const dialogRef = useRef<HTMLDialogElement>(null);
  const triggerRef = useRef<HTMLButtonElement>(null);
  const [selected, setSelected] = useState<number | null>(null);
  const [file, setFile] = useState<FileLink | null>();
  const [fileError, setFileError] = useState(false);
  const source = sources.find(s => selected !== null && s.n.includes(selected));
  const chunk = source?.chunks?.find(c => c.n === selected);
  const page = chunk?.page || (source?.n.length === 1 ? source.page : 0) || undefined;
  const version = chunk?.file_sha256 || undefined;
  const paperId = source?.kind === "note" ? undefined : source?.paper_id;

  useEffect(() => {
    if (selected === null || !source) return;
    const dialog = dialogRef.current;
    if (dialog && !dialog.open) dialog.showModal();
    if (!paperId) return;
    let active = true;
    void resolveFile(paperId, page, version)
      .then(value => { if (active) setFile(value); })
      .catch(() => { if (active) setFileError(true); });
    return () => { active = false; };
  }, [selected, source, paperId, page, version, resolveFile]);

  const openCitation = (target: HTMLButtonElement, number: number) => {
    triggerRef.current = target;
    setFile(undefined);
    setFileError(false);
    setSelected(number);
  };

  return <>
    <Markdown text={text} citation={(number, key) => {
      if (!sources.some(s => s.n.includes(number))) return null;
      return <button type="button" className="inline-citation" aria-label={`查看引用 ${number}`}
        aria-haspopup="dialog" key={key} onClick={event => openCitation(event.currentTarget, number)}>[{number}]</button>;
    }} />
    {showSources && <details className="answer-sources">
      <summary>查看依据（{sources.reduce((total, item) => total + item.n.length, 0)}）</summary>
      <div className="conversation-sources">{sources.map(item => <div className="source-card" key={item.n[0]}>
        <strong>{item.title}</strong><p className="hint">{sourceLabel(item)}</p>
        {item.n.map(number => <button type="button" className="ghost sm" key={number} aria-haspopup="dialog"
          onClick={event => openCitation(event.currentTarget, number)}>
          [{number}] {item.chunks?.find(c => c.n === number)?.section || item.section || "查看片段"}
        </button>)}
      </div>)}</div>
    </details>}
    {source && <dialog ref={dialogRef} className="citation-dialog" aria-labelledby={titleId}
      onClick={event => { if (event.target === event.currentTarget) event.currentTarget.close(); }}
      onClose={() => { setSelected(null); triggerRef.current?.focus(); }}>
      <div className="citation-content">
        <header className="citation-header">
          <span className="citation-kicker">引用 [{selected}] · {sourceLabel(source)}</span>
          <button autoFocus type="button" className="ghost" aria-label="关闭引用" onClick={() => dialogRef.current?.close()}>关闭</button>
        </header>
        <h2 id={titleId}>{source.title}</h2>
        <p className="hint">{[chunk?.section || source.section,
          page && file && !file.pageUnavailable ? `第 ${page} 页` : "无可用页码"].filter(Boolean).join(" · ")}</p>
        {chunk ? <blockquote>{chunk.text}</blockquote> : <p role="status">这条引用保留了来源信息，原文摘录不可用。</p>}
        {paperId && <div className="citation-actions">
          {file?.pageUnavailable && <span role="status">无法确认引用页码与当前文件版本一致。</span>}
          {file ? <a href={file.url} target="_blank" rel="noreferrer">{file.label} ↗</a> :
            <span role="status">{fileError ? "原文件状态读取失败" : file === null ? "当前记录缺少本地全文" : "正在查找原文件…"}</span>}
          {onOpenDetail && <button type="button" onClick={() => { dialogRef.current?.close(); onOpenDetail(paperId); }}>
            {file === null ? "去论文页补全文" : "打开论文记录"}
          </button>}
        </div>}
      </div>
    </dialog>}
  </>;
}

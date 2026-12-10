import { useRef, useState } from "react";
import { api, type ChatSearchPreview, type ChatSearchReceipt } from "../api";
import { sourceLabel } from "../labels";

export default function ConversationSearch({ preview, sessionId, messageId, onSaved, onOpenDetail }: {
  preview: ChatSearchPreview; sessionId: string; messageId: number;
  onSaved: (receipt: ChatSearchReceipt) => void; onOpenDetail: (id: string) => void;
}) {
  const [selected, setSelected] = useState(preview.recommended_ids);
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState("");
  const locked = useRef(false);
  const receipt = preview.receipt;
  if (!preview.candidates.length) return null;

  const save = async () => {
    if (!selected.length || locked.current) return;
    locked.current = true;
    setSaving(true); setError("");
    try { onSaved(await api.saveChatPapers(sessionId, messageId, selected)); }
    catch (e) { setError(String(e)); }
    finally { locked.current = false; setSaving(false); }
  };

  return <section className="conversation-search" aria-label="检索候选">
    {receipt ? <div className="search-receipt" role="status">
      <strong>新增 {receipt.saved.length} 篇 · 已在库 {receipt.existing.length} 篇 · 失败 {receipt.failed.length} 篇</strong>
      {[...receipt.saved, ...receipt.existing].map(paper => <button className="ghost sm" key={paper.source_id}
        onClick={() => onOpenDetail(paper.source_id)}>{paper.title} ↗</button>)}
      {receipt.failed.map(paper => <p className="hint" key={paper.source_id}>{paper.title} · {paper.reason}</p>)}
    </div> : <>
      <ul className="search-candidates">
        {preview.candidates.map(({ paper, duplicate_of }) => <li key={paper.source_id}>
          <label>
            <input type="checkbox" disabled={saving || !!duplicate_of}
              checked={selected.includes(paper.source_id)}
              onChange={() => setSelected(values => values.includes(paper.source_id)
                ? values.filter(id => id !== paper.source_id) : [...values, paper.source_id])} />
            <span><strong>{paper.title}</strong>
              <small>{[paper.authors[0], paper.year, sourceLabel(paper.source), duplicate_of && "已在库"].filter(Boolean).join(" · ")}</small>
            </span>
          </label>
        </li>)}
      </ul>
      {error && <p className="hint" role="alert">保存失败。{error}</p>}
      {preview.candidates.some(candidate => !candidate.duplicate_of) && <div className="search-candidate-actions">
        <button type="button" className="primary sm" disabled={saving || !selected.length}
          onClick={() => void save()}>{saving ? "正在保存…" : selected.length ? `保存所选（${selected.length}）` : "保存所选"}</button>
      </div>}
    </>}
  </section>;
}

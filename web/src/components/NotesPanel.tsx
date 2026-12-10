import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { api, type Note, type NoteBacklink, type NoteBrief, type NoteLink, type NoteLinkCandidate } from "../api";
import Markdown from "../md";

/** 光标往前找正在输入的 [[ 链接词；没有则返回 null。 */
function pendingLink(text: string, caret: number): string | null {
  const m = text.slice(0, caret).match(/\[\[([^\[\]]*)$/);
  return m ? m[1] : null;
}

/** 把 [[...]] 换成《标题》：正文交给 Markdown 渲染，链接另列可点清单。
 *  不在 Markdown 里塞 <a>，是为了不依赖 md 组件对自定义协议的处理。
 *  内容里不允许再出现方括号，否则一个未闭合的 [[ 会把后面的真链接一起吞掉。 */
function prettify(text: string, links: NoteLink[]): string {
  return text.replace(/\[\[([^\[\]]+)\]\]/g, (whole, inner: string) => {
    const hit = links.find(l => inner === `${l.kind}:${l.id}` || inner === l.title);
    if (!hit) return whole;
    return hit.missing ? `《${hit.title}》（已删除）` : `《${hit.title}》`;
  });
}

/** 从正文提取 #标签（Obsidian 式）。中英文、数字、连字符都算标签字符。 */
const TAG_RE = /#([\p{L}\p{N}_][\p{L}\p{N}_-]{0,19})/gu;
function extractTags(text: string): string[] {
  const out: string[] = [];
  for (const m of text.matchAll(TAG_RE)) {
    if (!out.includes(m[1])) out.push(m[1]);
    if (out.length >= 6) break;
  }
  return out;
}

/** 论文阅读笔记的结构化模板（参考 Obsidian 文献模板 / SCTO 工作流的 Source Note）：
 *  固定小节让每次笔记格式一致，日后检索、对比、回顾都能按小节定位。 */
const READ_TEMPLATE = `## 核心结论
一句话说清这篇论文的主张。

## 关键细节
- 方法：
- 数据与实验：
- 与我相关的地方：

## 我的评价
亮点 / 不足 / 可借鉴之处。

## 疑问与待办
还没想清的问题，下一步要查什么。`;

function fmtTime(iso: string): string {
  return (iso || "").slice(0, 16).replace("T", " ");
}

type Filter = "all" | "paper" | "solo";

export default function NotesPanel({ paperId, onOpenPaper, newNoteTick }: {
  /** 传了 = 详情页模式（只看这一篇的笔记）；不传 = 全局模式（侧边栏「我的笔记」入口）。 */
  paperId?: string | null;
  onOpenPaper?: (id: string) => void;
  /** 父组件（页面标题栏的「＋ 写笔记」）自增一次，就打开一次新编辑器。 */
  newNoteTick?: number;
}) {
  const global = !paperId;
  const [notes, setNotes] = useState<NoteBrief[]>([]);
  const [backlinks, setBacklinks] = useState<NoteBacklink[]>([]);
  const [query, setQuery] = useState("");
  const [filter, setFilter] = useState<Filter>("all");
  const [activeTag, setActiveTag] = useState<string | null>(null);
  const [editing, setEditing] = useState(false);
  const [draft, setDraft] = useState<Note | null>(null);
  const [title, setTitle] = useState("");
  const [body, setBody] = useState("");
  const [busy, setBusy] = useState(false);
  const [err, setErr] = useState("");
  const [confirmId, setConfirmId] = useState<string | null>(null);
  const [reading, setReading] = useState<Note | null>(null);
  const [openId, setOpenId] = useState<string | null>(null);
  const [candidates, setCandidates] = useState<NoteLinkCandidate[] | null>(null);
  const taRef = useRef<HTMLTextAreaElement>(null);

  const load = useCallback(() => {
    const q = query.trim();
    api.notes(global ? { q } : { paper_id: paperId!, q })
      .then(r => setNotes(r.notes)).catch(e => setErr(String(e)));
    if (!global) {
      // 反向链接失败不阻塞主列表：老库没有笔记表时忽略即可
      api.noteBacklinks("paper", paperId!).then(r => setBacklinks(r.links)).catch(() => setBacklinks([]));
    }
  }, [paperId, global, query]);

  useEffect(() => { void load(); }, [load]);
  useEffect(() => {
    setReading(null); setEditing(false); setQuery(""); setOpenId(null);
    setFilter("all"); setActiveTag(null);
  }, [paperId]);
  // 页面标题栏点了「＋ 写笔记」：tick 自增，打开新编辑器（与组件内部按钮同一条路径）
  useEffect(() => { if (newNoteTick) startNew(); }, [newNoteTick]);

  const startNew = () => {
    setEditing(true); setDraft(null); setTitle(""); setBody(""); setErr(""); setReading(null);
    requestAnimationFrame(() => taRef.current?.focus());
  };

  const startEdit = async (n: NoteBrief) => {
    setErr("");
    try {
      const full = await api.note(n.id);
      setEditing(true); setDraft(full.note); setReading(null);
      setTitle(full.note.title); setBody(full.note.body);
      requestAnimationFrame(() => taRef.current?.focus());
    } catch (e) { setErr(String(e)); }
  };

  const save = async () => {
    if (!title.trim()) { setErr("标题不能为空"); return; }
    setBusy(true); setErr("");
    try {
      const out = draft
        ? await api.updateNote(draft.id, title.trim(), body)
        : await api.createNote(title.trim(), body, paperId ?? null);
      setEditing(false); setDraft(null);
      // 保存后直接打开刚写的这条：立刻看到 Markdown 渲染结果和链接清单，
      // 而不是退回空态、还要自己去列表里找（Notion 保存即预览的行为）。
      setReading(out.note); setOpenId(out.note.id);
      load();
    } catch (e) { setErr(String(e)); }
    finally { setBusy(false); }
  };

  const remove = async (id: string) => {
    setBusy(true); setErr("");
    try {
      await api.deleteNote(id);
      setConfirmId(null);
      if (reading?.id === id) setReading(null);
      load();
    } catch (e) { setErr(String(e)); }
    finally { setBusy(false); }
  };

  const openOther = async (noteId: string) => {
    setErr("");
    try {
      setReading((await api.note(noteId)).note);
      setOpenId(noteId); setEditing(false);
    } catch (e) { setErr(String(e)); }
  };

  const onBodyInput = (e: React.ChangeEvent<HTMLTextAreaElement>) => {
    const v = e.target.value;
    setBody(v);
    const q = pendingLink(v, e.target.selectionStart ?? v.length);
    if (q === null) { setCandidates(null); return; }
    api.noteLinkCandidates(q, paperId ?? undefined)
      .then(r => setCandidates([...r.papers, ...r.notes].slice(0, 8)))
      .catch(() => setCandidates(null));
  };

  const insertLink = (c: NoteLinkCandidate) => {
    const ta = taRef.current;
    if (!ta) return;
    const caret = ta.selectionStart ?? body.length;
    const before = body.slice(0, caret).replace(/\[\[[^\[\]]*$/, `[[${c.kind}:${c.id}]]`);
    setBody(before + body.slice(caret));
    setCandidates(null);
    requestAnimationFrame(() => { ta.focus(); ta.setSelectionRange(before.length, before.length); });
  };

  const insertTemplate = () => {
    const merged = body.trim() ? `${body.replace(/\s+$/, "")}\n\n${READ_TEMPLATE}` : READ_TEMPLATE;
    setBody(merged);
    requestAnimationFrame(() => {
      const ta = taRef.current;
      if (ta) { ta.focus(); ta.setSelectionRange(merged.length, merged.length); }
    });
  };

  const jump = (l: NoteLink) => {
    if (l.missing) return;
    if (l.kind === "paper") onOpenPaper?.(l.id);
    else void openOther(l.id);
  };

  /** 前端筛选：来源类型 + 标签。搜索已由后端按标题/正文完成。 */
  const visible = useMemo(() => {
    let list = notes;
    if (filter !== "all") list = list.filter(n => filter === "paper" ? !!n.paper_id : !n.paper_id);
    if (activeTag) list = list.filter(n => extractTags(n.body).includes(activeTag));
    return list;
  }, [notes, filter, activeTag]);

  const allTags = useMemo(() => {
    const seen: string[] = [];
    for (const n of notes) for (const t of extractTags(n.body)) if (!seen.includes(t)) seen.push(t);
    return seen.slice(0, 14);
  }, [notes]);

  const noteMeta = (n: NoteBrief) => n.paper_id
    ? (n.paper_title ? `论文 · ${n.paper_title}` : "论文")
    : "独立笔记";

  const editor = <div className="note-editor">
    <input className="note-title-input" aria-label="笔记标题"
      placeholder={global ? "标题，例如：RAG 召回分层心得" : "标题，例如：这篇的 baseline 选择"}
      maxLength={120} value={title} onChange={e => setTitle(e.target.value)} disabled={busy} />
    <div className="note-editor-body">
      <textarea ref={taRef} aria-label="笔记正文" rows={14} maxLength={20000}
        placeholder={"写你的理解。输入 [[ 可以链接到论文或其它笔记，例如 [[paper:arxiv:1706.03762]]。\n支持 Markdown；用 #标签 归类，例如 #推荐系统。"}
        value={body} onChange={onBodyInput} disabled={busy}
        onKeyDown={e => { if (e.key === "Escape") setCandidates(null); }} />
      {candidates && candidates.length > 0 && <div className="link-popover" role="listbox">
        <span className="hint">链接到</span>
        {candidates.map(c => <button key={`${c.kind}:${c.id}`} role="option" aria-selected={false}
          onClick={() => insertLink(c)}>
          <em>{c.kind === "paper" ? "论文" : "笔记"}</em>{c.title}
        </button>)}
      </div>}
    </div>
    <div className="note-editor-foot">
      <span className="note-editor-tools">
        <button type="button" className="ghost sm" disabled={busy} onClick={insertTemplate}
          title="插入「核心结论 / 关键细节 / 我的评价 / 疑问与待办」四段式骨架">插入阅读模板</button>
        <span className="hint">{body.length} 字</span>
      </span>
      <span className="note-editor-actions">
        <button className="ghost sm" disabled={busy} onClick={() => { setEditing(false); setCandidates(null); }}>取消</button>
        <button className="primary sm" disabled={busy || !title.trim()} onClick={() => void save()}>
          {busy ? "保存中…" : draft ? "保存修改" : "保存笔记"}
        </button>
      </span>
    </div>
  </div>;

  const readingPane = reading && <div className="note-reading">
    <header>
      <div className="note-reading-title">
        <strong>{reading.title}</strong>
        <span className="hint">
          {reading.paper_id ? (notes.find(n => n.id === reading.id)?.paper_title ?? "论文") : "独立笔记"}
          {" · "}{fmtTime(reading.updated_at)} · {reading.body.length} 字
        </span>
      </div>
      <span className="note-ops">
        {reading.paper_id && onOpenPaper &&
          <button className="ghost sm" title="打开这篇论文" onClick={() => onOpenPaper(reading.paper_id!)}>看论文</button>}
        <button className="ghost sm" onClick={() => void startEdit(notes.find(n => n.id === reading.id) ?? reading)}>编辑</button>
        {confirmId === reading.id
          ? <>
            <button className="danger sm" disabled={busy} onClick={() => void remove(reading.id)}>确认删除</button>
            <button className="ghost sm" disabled={busy} onClick={() => setConfirmId(null)}>取消</button>
          </>
          : <button className="ghost sm" disabled={busy} onClick={() => setConfirmId(reading.id)}>删除</button>}
      </span>
    </header>
    <Markdown className="body-md" text={prettify(reading.body, reading.links)} />
    {(() => {
      const tags = extractTags(reading.body);
      return tags.length > 0 && <div className="note-reading-tags">
        {tags.map(t => <em key={t}>#{t}</em>)}
      </div>;
    })()}
    {reading.links.length > 0 && <div className="note-links">
      <span className="hint">链接</span>
      {reading.links.map((l, i) => <button key={`${l.kind}:${l.id}:${i}`} disabled={l.missing}
        onClick={() => jump(l)} title={l.missing ? "目标已删除" : `跳转到《${l.title}》`}>
        {l.kind === "paper" ? "论文" : "笔记"} · {l.title}{l.missing ? "（已删除）" : ""}
      </button>)}
    </div>}
  </div>;

  const mainPlaceholder = <div className="notes-main-empty">
    <h3>{visible.length ? "选择左侧笔记，或开始新的记录" : "开始记录你的理解"}</h3>
    <p>支持 Markdown、<code>#标签</code> 归类、<code>[[</code> 链接到论文或其它笔记。</p>
    {/* 页头已经有一个「＋ 写笔记」主按钮，这里不再放第二个实心按钮，改用文字链 */}
    <button className="link-btn" onClick={startNew}>直接写一条 →</button>
  </div>;

  const listItems = (compact: boolean) => visible.map(n => {
    const tags = extractTags(n.body);
    const isOpen = openId === n.id;
    return <article className={`note-item ${isOpen ? "on" : ""}`} key={n.id}>
      <button className="note-open" onClick={() => void openOther(n.id)}>
        <strong>{n.title}</strong>
        <span className="note-meta">
          <span>{noteMeta(n)}</span>
          <span className="dot">·</span>
          <span>{fmtTime(n.updated_at)}</span>
          <span className="dot">·</span>
          <span>{n.body.length} 字</span>
        </span>
        {tags.length > 0 && <span className="note-tags">
          {tags.map(t => <em key={t} onClick={e => { e.stopPropagation(); setActiveTag(activeTag === t ? null : t); }}>#{t}</em>)}
        </span>}
        {!compact && <p className="note-preview">{n.body.replace(/\[\[([^\[\]]+)\]\]/g, "《…》").replace(/#([\p{L}\p{N}_][\p{L}\p{N}_-]{0,19})/gu, "#$1").slice(0, 120) || "（空白笔记）"}</p>}
      </button>
      {!compact && <span className="note-ops">
        {n.paper_id && onOpenPaper &&
          <button className="ghost sm" disabled={busy} title="打开这篇论文"
            onClick={() => onOpenPaper(n.paper_id!)}>看论文</button>}
        <button className="ghost sm" disabled={busy} onClick={() => void startEdit(n)}>编辑</button>
        {confirmId === n.id
          ? <>
            <button className="danger sm" disabled={busy} onClick={() => void remove(n.id)}>确认删除</button>
            <button className="ghost sm" disabled={busy} onClick={() => setConfirmId(null)}>取消</button>
          </>
          : <button className="ghost sm" disabled={busy} onClick={() => setConfirmId(n.id)}>删除</button>}
      </span>}
    </article>;
  });

  const emptyState = <p className="hint notes-empty">
    {query.trim() || activeTag || filter !== "all"
      ? "没有匹配的笔记，换个关键词或清空筛选。"
      : global
        ? "还没有任何笔记。点右上角「＋ 写笔记」开始。"
        : "这篇论文下还没有笔记。点右上角「＋ 写笔记」写第一条。"}
  </p>;

  if (global) {
    return <div className="notes-panel global">
      {err && <div className="local-error" role="alert">{err}</div>}
      <div className="notes-cols">
        <aside className="notes-side">
          <div className="notes-side-tools">
            <input className="notes-search" aria-label="搜索笔记"
              placeholder="搜索笔记标题或正文…" value={query}
              onChange={e => setQuery(e.target.value)} />
            <div className="notes-filters" role="group" aria-label="筛选笔记">
              {([["all", "全部"], ["paper", "论文笔记"], ["solo", "独立笔记"]] as [Filter, string][]).map(([k, label]) =>
                <button key={k} className={`notes-filter ${filter === k ? "on" : ""}`}
                  onClick={() => setFilter(k)}>{label}</button>)}
            </div>
            {allTags.length > 0 && <div className="notes-tagbar">
              {allTags.map(t => <button key={t} className={`note-tag-chip ${activeTag === t ? "on" : ""}`}
                onClick={() => setActiveTag(activeTag === t ? null : t)}>#{t}</button>)}
            </div>}
          </div>
          <div className="notes-side-list">
            {notes.length === 0 ? emptyState
              : visible.length === 0 ? emptyState
                : listItems(true)}
          </div>
        </aside>
        <section className="notes-main">
          {editing ? editor : reading ? readingPane : mainPlaceholder}
        </section>
      </div>
    </div>;
  }

  return <div className="notes-panel inline">
    <div className="notes-head">
      {!editing && <button className="primary sm" disabled={busy} onClick={startNew}>＋ 写笔记</button>}
    </div>
    {err && <div className="local-error" role="alert">{err}</div>}
    {editing && editor}
    {!editing && notes.length === 0 && emptyState}
    {!editing && notes.map(n => <article className={`note-item ${openId === n.id ? "on" : ""}`} key={n.id}>
      <header>
        <button className="note-open" onClick={() => void openOther(n.id)}>
          <strong>{n.title}</strong>
          <span className="note-meta">
            <span>{noteMeta(n)}</span>
            <span className="dot">·</span>
            <span>{fmtTime(n.updated_at)}</span>
            <span className="dot">·</span>
            <span>{n.body.length} 字</span>
          </span>
        </button>
        <span className="note-ops">
          <button className="ghost sm" disabled={busy} onClick={() => void startEdit(n)}>编辑</button>
          {confirmId === n.id
            ? <>
              <button className="danger sm" disabled={busy} onClick={() => void remove(n.id)}>确认删除</button>
              <button className="ghost sm" disabled={busy} onClick={() => setConfirmId(null)}>取消</button>
            </>
            : <button className="ghost sm" disabled={busy} onClick={() => setConfirmId(n.id)}>删除</button>}
        </span>
      </header>
      <p className="note-preview">{n.body.replace(/\[\[([^\[\]]+)\]\]/g, "《…》").slice(0, 160) || "（空白笔记）"}</p>
    </article>)}
    {reading && readingPane}
    {backlinks.length > 0 && <div className="note-backlinks">
      <h4>被 {backlinks.length} 条笔记引用</h4>
      {backlinks.map(b => <button key={b.note_id} onClick={() => void openOther(b.note_id)}>
        {b.note_title}
      </button>)}
    </div>}
  </div>;
}

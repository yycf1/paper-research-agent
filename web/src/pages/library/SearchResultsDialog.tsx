import { useState } from "react";
import { api, type SearchReply } from "../../api";
import { sourceLabel } from "../../labels";

/**
 * 检索预览：候选勾选、摘要展开、收入分组与「保存并下载全文」。
 * 选择状态与入库调用收敛在此；入库完成后的列表刷新、下载任务接管、
 * 分组过滤联动通过 onIngested 交回页面。
 */
export default function SearchResultsDialog({
  preview,
  onClose,
  onError,
  onIngested,
}: {
  preview: SearchReply;
  onClose: () => void;
  onError: (msg: string) => void;
  /** 入库完成的回调：结果 + 收入的分组名 + 是否请求了全文下载。 */
  onIngested: (out: Awaited<ReturnType<typeof api.ingest>>, ingestTag: string, download: boolean) => void;
}) {
  const [selected, setSelected] = useState<Set<string>>(new Set());
  const [openAbs, setOpenAbs] = useState<Set<string>>(new Set());
  const [ingestTag, setIngestTag] = useState(preview.topics[0] ?? "");
  const [ingesting, setIngesting] = useState(false);

  const freshCount = preview.candidates.filter((c) => !c.duplicate_of).length;
  // 各源候选数：键是源标识，直接甩 JSON 给用户看太难读，换成「OpenAlex 20 · arXiv 20」
  const hitsText = Object.entries(preview.source_hits ?? {})
    .map(([name, n]) => `${sourceLabel(name)} ${n}`)
    .join(" · ");

  const toggleCandidate = (sid: string) =>
    setSelected((cur) => {
      const next = new Set(cur);
      if (next.has(sid)) next.delete(sid);
      else next.add(sid);
      return next;
    });

  const doIngest = async (download: boolean) => {
    setIngesting(true);
    try {
      const chosen = preview.candidates.filter((c) => selected.has(c.source_id));
      const out = await api.ingest(chosen, ingestTag.trim(), download);
      onIngested(out, ingestTag.trim(), download);
    } catch (e) {
      onError(String(e));
    } finally {
      setIngesting(false);
    }
  };

  return (
    <div className="modal-mask" onClick={ingesting ? undefined : onClose}>
      <div className="modal" onClick={(e) => e.stopPropagation()}>
        <div className="modal-head">
          <div>
            <div className="modal-title">
              检索到 {preview.candidates.length} 条候选（新 {freshCount} 条，库内已有{" "}
              {preview.candidates.length - freshCount} 条）
            </div>
            <div className="hint">
              主题：{preview.topics.join(" / ")}
              {preview.optimized ? "（已自动优化）" : ""}
              {hitsText ? ` · 各源候选：${hitsText}` : ""}
            </div>
          </div>
          <button className="modal-x" onClick={onClose} aria-label="关闭">
            ✕
          </button>
        </div>
        <div className="modal-body">
          {preview.candidates.map((c) => (
            <div
              key={c.source_id}
              className={`cand ${c.duplicate_of ? "dup" : ""} ${selected.has(c.source_id) ? "on" : ""}`}
            >
              <label className="cand-pick" title="勾选后可以保存 / 下载这篇">
                <input
                  type="checkbox"
                  aria-label={`选择《${c.title}》`}
                  checked={selected.has(c.source_id)}
                  disabled={ingesting}
                  onChange={() => toggleCandidate(c.source_id)}
                />
              </label>
              <div className="cand-body">
                <div className="cand-line">
                  <span className={`tag src src-${c.source}`} title={`来自 ${sourceLabel(c.source)}`}>
                    {sourceLabel(c.source)}
                  </span>
                  {c.landing_page ? (
                    <a
                      className="cand-title"
                      href={c.landing_page}
                      target="_blank"
                      rel="noreferrer"
                      title={`在新标签页打开来源页面：${c.landing_page}`}
                    >
                      {c.title}
                    </a>
                  ) : (
                    <span className="cand-title">{c.title}</span>
                  )}
                </div>
                <div className="cand-meta">
                  <span className="hint">
                    {c.year ?? "-"} · 被引 {c.citations ?? "-"} ·{" "}
                    {c.has_pdf ? "提供全文链接（未下载）" : "无全文链接"}
                  </span>
                  {c.duplicate_of && (
                    <span className="tag">库内已有，可勾选补全文</span>
                  )}
                  {!!(c.abstract ?? "").trim() && (
                    <button
                      type="button"
                      className="ghost sm cand-abs-toggle"
                      onClick={() =>
                        setOpenAbs((cur) => {
                          const next = new Set(cur);
                          if (next.has(c.source_id)) next.delete(c.source_id);
                          else next.add(c.source_id);
                          return next;
                        })
                      }
                    >
                      {openAbs.has(c.source_id) ? "收起摘要" : "看摘要"}
                    </button>
                  )}
                </div>
                {openAbs.has(c.source_id) && !!(c.abstract ?? "").trim() && (
                  <p className="cand-abstract">{c.abstract}</p>
                )}
              </div>
            </div>
          ))}
        </div>
        <div className="modal-foot">
          <span
            className="chip"
            onClick={() =>
              setSelected(
                new Set(
                  preview.candidates
                    .filter((c) => !c.duplicate_of)
                    .map((c) => c.source_id),
                ),
              )
            }
          >
            全选新的
          </span>
          <input
            type="text"
            className="modal-foot-input"
            placeholder="收入分组（如：知识图谱调研）"
            value={ingestTag}
            onChange={(e) => setIngestTag(e.target.value)}
          />
          <button
            className="modal-foot-btn"
            disabled={ingesting || selected.size === 0}
            onClick={() => void doIngest(false)}
          >
            仅保存信息
          </button>
          <button
            className="primary modal-foot-btn"
            disabled={ingesting || selected.size === 0}
            onClick={() => void doIngest(true)}
          >
            {ingesting ? "保存中…" : `保存并下载全文（${selected.size}）`}
          </button>
        </div>
      </div>
    </div>
  );
}

import { createPortal } from "react-dom";
import { useEffect, useState } from "react";
import { api, type Job, type StatusSummary } from "../api";
import PaperDetail from "../components/PaperDetail";
import DownloadProgress from "../components/DownloadProgress";
import OnboardingGuide from "../components/OnboardingGuide";
import Icon from "../components/Icon";
import { TextPromptModal } from "../components/Modal";
import GroupChips from "./library/GroupChips";
import SearchPanel, { type SearchFilters } from "./library/SearchPanel";
import SearchResultsDialog from "./library/SearchResultsDialog";
import { useLibraryData } from "./library/useLibraryData";
import { STATUS_ORDER, STATUS_HELP, STAGE_EXPLANATION, statusLabel } from "../labels";
import StatusSteps from "../components/StatusSteps";

/** 表格行的错误摘要：原始报错（长 URL + 状态码）收敛为一句话，全文留在 title 提示。 */
function fmtError(raw: string): string {
  const ERR_LABELS: Record<string, string> = {
    "403": "源站拒绝访问",
    "404": "全文不存在",
    "401": "需要授权",
    "429": "请求过频",
    "500": "源站异常",
    "502": "源站异常",
    "503": "源站异常",
  };
  const m = raw.match(/->\s*HTTP\s+(\d{3})/i);
  if (m) return `${ERR_LABELS[m[1]] ?? "下载失败"}（${m[1]}）`;
  if (/timed?[\s-]?out|timeout/i.test(raw)) return "连接超时";
  if (/非 PDF|not a pdf|text\/html/i.test(raw)) return "返回内容不是 PDF";
  return raw.length > 64 ? `${raw.slice(0, 61)}…` : raw;
}

export default function Library({
  summary,
  detailId,
  onOpenDetail,
  onChanged,
  onStartAgent,
  view = "library",
  groupHost,
  onDiscover,
  onResearch,
  onboard,
}: {
  summary: StatusSummary | null;
  detailId: string | null;
  onOpenDetail: (id: string | null) => void;
  onChanged: () => void;
  onStartAgent: (task: string, anchor: string) => void;
  view?: "library" | "discover";
  groupHost?: HTMLElement | null;
  onDiscover?: () => void;
  onResearch?: (ids: string[], compare: boolean) => void;
  /** 研究准备清单的驱动状态与动作（Workspace 提供）；discover 视图不显示清单。 */
  onboard?: {
    hasKey: boolean;
    askedOnce: boolean;
    onOpenSettings: () => void;
    onAsk: () => void;
  } | null;
}) {
  const lib = useLibraryData(summary);
  const {
    papers, total, loading, err, tagInfo,
    status, setStatus, tag, setTag, untaggedOnly, setUntaggedOnly,
    manualOnly, setManualOnly,
    q, qInput, setQInput, load, loadMore, loadTags, knownTitles,
  } = lib;

  // 检索预览（发现视图）：结果与运行态在页面层，表单内聚在 SearchPanel
  const [searching, setSearching] = useState(false);
  const [preview, setPreview] = useState<Awaited<ReturnType<typeof api.search>> | null>(null);
  // 页面级操作错误（检索/入库/上传/批量操作）；列表加载错误在 useLibraryData 里
  const [errHard, setErrHard] = useState("");

  const [downloadJob, setDownloadJob] = useState<Job | null>(null);
  const [downloadPollError, setDownloadPollError] = useState("");
  const [notes, setNotes] = useState<string[]>([]);
  const [uploading, setUploading] = useState(false);

  // 多选归类
  const [checked, setChecked] = useState<Set<string>>(new Set());
  const [bulkBusy, setBulkBusy] = useState(false);
  const [newGroupPrompt, setNewGroupPrompt] = useState(false);
  const [deleteTargets, setDeleteTargets] = useState<
    { id: string; title: string }[] | null
  >(null);
  const [deleteProgress, setDeleteProgress] = useState(0);

  useEffect(() => {
    if (!downloadJob || downloadJob.status !== "running") return;
    const timer = window.setInterval(() => {
      api
        .job(downloadJob.id)
        .then((job) => {
          setDownloadJob(job);
          if (job.status !== "running") onChanged();
        })
        .catch((e) => {
          setDownloadPollError(
            `暂时无法读取下载进度：${e}。已保存的信息仍在文献库，可到任务记录查看。`,
          );
          window.clearInterval(timer);
        });
    }, 1200);
    return () => window.clearInterval(timer);
  }, [downloadJob, onChanged]);

  const doSearch = async (query: string, filters: SearchFilters) => {
    if (!query || filters.sources.length === 0) return;
    setSearching(true);
    setErrHard("");
    setNotes([]);
    try {
      const out = await api.search(query, filters);
      setPreview(out);
      setNotes(out.notes);
    } catch (e) {
      setErrHard(String(e));
    } finally {
      setSearching(false);
    }
  };
  const errAll = err || errHard;

  const onIngested = async (
    out: Awaited<ReturnType<typeof api.ingest>>,
    ingestTag: string,
    download: boolean,
  ) => {
    if (out.download_job) {
      setDownloadJob(out.download_job);
      setDownloadPollError("");
    } else if (downloadJob?.status !== "running") {
      setDownloadJob(null);
      setDownloadPollError("");
    }
    setPreview(null);
    setNotes([
      `已新增 ${out.ingested} 条文献信息；${out.duplicates} 条与库内记录重复。${download ? out.download_job ? "已提交所选论文的全文下载任务，结果见下方。" : "当前服务仅保存了信息，未提交下载任务；请使用新版服务地址。" : "仅保存信息，尚未下载全文。"}`,
    ]);
    // 总是刷新列表：目标分组与当前过滤相同时 setTag 不触发重渲染
    if (ingestTag && tag !== ingestTag) {
      setUntaggedOnly(false);
      setTag(ingestTag);
    } else {
      await load();
    }
    onChanged();
    loadTags();
  };

  const doUpload = async (file: File) => {
    setUploading(true);
    setErrHard("");
    try {
      const out = await api.upload(file);
      setNotes([
        out.is_new
          ? `已上传：${out.paper.title}（可直接「一键处理」）`
          : `该文件已存在（幂等跳过）：${out.paper.title}`,
      ]);
      setTag("");
      setUntaggedOnly(false);
      if (!tag && !untaggedOnly) await load();
      onChanged();
      loadTags();
    } catch (e) {
      setErrHard(String(e));
    } finally {
      setUploading(false);
    }
  };

  const onGroupMutated = (
    change: { kind: "create" | "rename" | "delete"; name: string; oldName?: string },
  ) => {
    if (change.kind === "rename" && change.oldName && tag === change.oldName) setTag(change.name);
    else if (change.kind === "delete" && tag === change.name) setTag("");
    else void load();
    loadTags();
  };

  // ---- 多选归类 ----

  const toggleChecked = (sid: string) =>
    setChecked((cur) => {
      const next = new Set(cur);
      if (next.has(sid)) next.delete(sid);
      else next.add(sid);
      return next;
    });

  const allVisibleChecked =
    papers.length > 0 && papers.every((p) => checked.has(p.source_id));

  const toggleAllVisible = () =>
    setChecked((cur) => {
      if (papers.every((p) => cur.has(p.source_id))) {
        const next = new Set(cur);
        papers.forEach((p) => next.delete(p.source_id));
        return next;
      }
      return new Set([...cur, ...papers.map((p) => p.source_id)]);
    });

  const applyBulk = async (name: string) => {
    if (checked.size === 0 || !name) return;
    setBulkBusy(true);
    setErrHard("");
    try {
      const out = await api.batchTag([...checked], name);
      setNotes([`已把 ${out.updated} 篇移入分组「${name}」。`]);
      setChecked(new Set());
      setUntaggedOnly(false);
      setTag(name);
      loadTags();
      onChanged();
    } catch (e) {
      setErrHard(String(e));
    } finally {
      setBulkBusy(false);
    }
  };

  const removeBulk = async () => {
    if (checked.size === 0) return;
    setBulkBusy(true);
    setErrHard("");
    try {
      const out = await api.batchTag([...checked], null);
      setNotes([`已把 ${out.updated} 篇移出分组。`]);
      setChecked(new Set());
      loadTags();
      load();
      onChanged();
    } catch (e) {
      setErrHard(String(e));
    } finally {
      setBulkBusy(false);
    }
  };

  const downloadSelected = async () => {
    setBulkBusy(true); setErrHard("");
    try {
      setDownloadJob(await api.download([...checked]));
      setDownloadPollError("");
      setNotes(["已提交所选论文的全文下载；不自动解析或调用模型。"]);
    } catch (e) { setErrHard(String(e)); }
    finally { setBulkBusy(false); }
  };

  const deleteSelected = async () => {
    if (!deleteTargets || bulkBusy) return;
    const targets = [...deleteTargets];
    setBulkBusy(true);
    setDeleteProgress(0);
    setErrHard("");
    const failed = new Set<string>();
    const errors: string[] = [];
    for (const [index, target] of targets.entries()) {
      try {
        const result = await api.deletePaper(target.id);
        if (result.cleanup_pending) errors.push(`${target.title}：记录已移除，部分产物待清理，可在任务记录中重试。`);
        else if (!result.ok) throw new Error("服务未确认删除成功");
      } catch (e) {
        failed.add(target.id);
        errors.push(`${target.title}：${e}`);
      }
      setDeleteProgress(index + 1);
    }
    setChecked(failed);
    setDeleteTargets(null);
    setBulkBusy(false);
    setNotes([
      `已删除 ${targets.length - failed.size} 篇${failed.size ? `；${failed.size} 篇未删除，已保留勾选，可重试。` : "。"}`,
    ]);
    await load();
    if (errors.length) setNotes((current) => [...current, ...errors]);
    void loadTags();
    onChanged();
  };

  const groupPanel = (
    <GroupChips
      tagInfo={tagInfo}
      tag={tag}
      untaggedOnly={untaggedOnly}
      onSelectAll={() => {
        setTag("");
        setUntaggedOnly(false);
      }}
      onSelectGroup={(name) => {
        setUntaggedOnly(false);
        setTag(name);
      }}
      onSelectUntagged={() => {
        setTag("");
        setUntaggedOnly(true);
      }}
      onGroupMutated={onGroupMutated}
      onError={setErrHard}
    />
  );

  return (
    <div
      className={`library ${view === "discover" ? "discovery-view" : "library-view"}${detailId ? " with-detail" : ""}`}
    >
      <div className="list-pane">
        <div className="workspace-heading">
          <div>
            <span className="eyebrow">
              {view === "library" ? "YOUR RESEARCH LIBRARY" : "DISCOVER PAPERS"}
            </span>
            <h1>{view === "library" ? "文献库" : "发现论文"}</h1>
            <p>
              {view === "library"
                ? "把论文整理成可以持续追问的研究资料。"
                : "检索公开学术来源，选择论文后可同时保存信息并下载全文。"}
            </p>
          </div>
          <div className="heading-actions">
            {view === "library" && <a className="btn-outline research-demo-entry" href="?demo=research">体验只读示例 ↗</a>}
            <label className="btn-outline upload-btn">
              {uploading ? "导入中…" : "导入文献"}
              <input
                type="file"
                accept=".pdf,.docx"
                hidden
                disabled={uploading}
                aria-label="导入 PDF 或 DOCX"
                onChange={(e) => {
                  const file = e.target.files?.[0];
                  if (file) void doUpload(file);
                  e.currentTarget.value = "";
                }}
              />
            </label>
            {view === "library" && (
              <button className="primary" onClick={onDiscover}>
                <Icon name="plus" size={15} />
                发现论文
              </button>
            )}
          </div>
        </div>
        {view === "library" && onboard && (
          <OnboardingGuide
            state={{
              hasKey: onboard.hasKey,
              totalPapers: summary?.total ?? 0,
              indexed: (summary?.vector_chunks ?? 0) > 0,
              askedOnce: onboard.askedOnce,
              uploading,
            }}
            onUpload={(file) => void doUpload(file)}
            onDiscover={onDiscover}
            onOpenSettings={onboard.onOpenSettings}
            onAsk={onboard.onAsk}
          />
        )}
        {view === "discover" && (
          <div className="discovery-guide">
            <span>01 搜索主题</span>
            <span>02 预览候选</span>
            <span>03 保存并下载全文</span>
          </div>
        )}
        {view === "discover" && (
          <SearchPanel searching={searching} showSamples={!preview} onSearch={(query, filters) => void doSearch(query, filters)} />
        )}
        <div className="lib-filter">
          <div className="library-filter-row">
            <input
              type="text"
              className="lib-q"
              placeholder="库内筛选：标题 / 作者 / DOI…"
              value={qInput}
              onChange={(e) => setQInput(e.target.value)}
            />
            <label className="library-group-select">
              分组{" "}
              <select
                aria-label="筛选文献分组"
                value={untaggedOnly ? "__untagged__" : tag}
                onChange={(e) => {
                  setUntaggedOnly(e.target.value === "__untagged__");
                  setTag(
                    e.target.value === "__untagged__" ? "" : e.target.value,
                  );
                }}
              >
                <option value="">全部分组</option>
                {(tagInfo?.tags ?? []).map((g) => (
                  <option key={g.name} value={g.name}>
                    {g.name}（{g.count}）
                  </option>
                ))}
                <option value="__untagged__">未分组</option>
              </select>
            </label>
          </div>
          <span
            className="hint filter-label"
            title="数量按整个文献库统计，不随当前分组变化"
          >
            处理阶段（全库计数）
            {summary?.askable !== undefined && (
              <> · 现在能问答 <strong>{summary.askable}</strong> 篇</>
            )}
          </span>
          <div className="seg" aria-label="按处理阶段筛选">
            <button
              className={`seg-item ${status === "" ? "on" : ""}`}
              onClick={() => setStatus("")}
            >
              全部 {summary?.total ?? ""}
            </button>
            {STATUS_ORDER.filter((s) => summary?.counts[s]).map((s) => (
              <button
                key={s}
                title={STATUS_HELP[s]}
                className={`seg-item ${status === s ? "on" : ""}`}
                onClick={() => setStatus(s)}
              >
                {statusLabel(s)} {summary?.counts[s]}
              </button>
            ))}
            {!!summary?.needs_manual && (
              <button
                title="自动下载已判定无法获取（无开放副本或来源拒绝）的论文；打开详情可从来源页下载后上传补充"
                className={`seg-item manual-chip ${manualOnly ? "on" : ""}`}
                aria-pressed={manualOnly}
                onClick={() => setManualOnly(!manualOnly)}
              >
                待手动补充 {summary.needs_manual}
              </button>
            )}
          </div>
          {/* 阶段说明默认收起：三行灰字常驻会把首屏重心压在解释上，
              而每个 tab 本身已有 title 悬浮提示。 */}
          <details className="stage-explanation">
            <summary>这几个阶段是什么意思</summary>
            <p>{status ? STATUS_HELP[status] : STAGE_EXPLANATION}</p>
          </details>
        </div>
        {view === "library" &&
          (groupHost ? createPortal(groupPanel, groupHost) : groupPanel)}
        {checked.size > 0 && (
          <div className="lib-bulk">
            <span className="bulk-count">已选 {checked.size} 篇</span>
            <button disabled={bulkBusy || checked.size > 200 || downloadJob?.status === "running"} title="每批最多下载 200 篇" onClick={() => void downloadSelected()}>仅下载所选全文</button>
            {checked.size > 200 && <span className="hint">每批下载最多 200 篇，请减少勾选。</span>}
            <button
              className="primary"
              disabled={bulkBusy || checked.size < 2 || checked.size > 6}
              onClick={() => onResearch?.([...checked], true)}
            >
              比较所选论文
            </button>
            <button
              disabled={bulkBusy || checked.size > 6}
              onClick={() => onResearch?.([...checked], false)}
            >
              向所选论文提问
            </button>
            {checked.size > 6 && (
              <span className="hint">每次研究最多选择 6 篇</span>
            )}
            <button
              disabled={bulkBusy}
              onClick={() => setNewGroupPrompt(true)}
              title="移动到新建分组"
            >
              移动到新建分组…
            </button>
            <select
              value=""
              onChange={(e) => {
                if (e.target.value) void applyBulk(e.target.value);
              }}
              disabled={bulkBusy}
            >
              <option value="">移动到分组…</option>
              {(tagInfo?.tags ?? []).map((g) => (
                <option key={g.name} value={g.name}>
                  {g.name}
                </option>
              ))}
            </select>
            <button
              className="ghost sm"
              onClick={removeBulk}
              disabled={bulkBusy}
            >
              移出分组
            </button>
            <button
              className="danger sm"
              disabled={bulkBusy}
              onClick={() =>
                setDeleteTargets(
                  [...checked].map((id) => ({
                    id,
                    title: knownTitles.current.get(id) ?? id,
                  })),
                )
              }
            >
              删除所选论文
            </button>
            <button
              className="ghost sm"
              disabled={bulkBusy}
              onClick={() => setChecked(new Set())}
            >
              清空选择
            </button>
          </div>
        )}
        {(notes.length > 0 || errAll) && (
          <div className="lib-notes">
            {errAll && <div className="err">⚠ {errAll}</div>}
            {notes.map((n, i) => (
              <div key={i} className="hint">
                · {n}
              </div>
            ))}
          </div>
        )}
        {downloadJob && (
          <DownloadProgress
            job={downloadJob}
            onOpenDetail={(id) => onOpenDetail(id)}
            onRetried={(job) => { setDownloadJob(job); setDownloadPollError(""); }}
          />
        )}
        {downloadPollError && (
          <div className="local-error" role="alert">
            {downloadPollError}
            <button
              onClick={() => {
                if (downloadJob)
                  api
                    .job(downloadJob.id)
                    .then((job) => {
                      setDownloadJob(job);
                      setDownloadPollError("");
                      onChanged();
                    })
                    .catch((e) => setDownloadPollError(String(e)));
              }}
            >
              刷新下载进度
            </button>
          </div>
        )}
        <div className="table-wrap">
          {loading ? (
            <div className="loading">
              <span className="spin" />
              加载中…
            </div>
          ) : papers.length === 0 ? (
            view === "discover" ? (
              <div className="empty-state">
                <div className="es-title">还没有检索结果</div>
                <div className="es-sub">在上方输入主题（英文学术表述更准），选好来源后点「检索」。</div>
              </div>
            ) : q || status || tag || untaggedOnly || manualOnly ? (
              <div className="empty-state">
                <div className="es-title">
                  {q || status
                    ? "没有符合筛选条件的论文"
                    : untaggedOnly
                      ? "没有未分组的论文"
                      : "该分组下暂无论文"}
                </div>
                <div className="es-sub">当前筛选没有匹配的论文，试着放宽条件。</div>
              </div>
            ) : (
              <div className="empty-state">
                <div className="es-title">文献库还是空的</div>
                <div className="es-sub">
                  用右上角「导入文献」上传本地 PDF/DOCX，或去「发现论文」按主题检索。
                  上方的「研究准备清单」会跟着你的进度走。
                </div>
              </div>
            )
          ) : (
            <table className="papers">
              <thead>
                <tr>
                  <th style={{ width: 34 }}>
                    <input
                      type="checkbox"
                      disabled={bulkBusy}
                      checked={allVisibleChecked}
                      onChange={toggleAllVisible}
                      title="全选本页"
                    />
                  </th>
                  <th>论文与研究主题（{total} 篇）</th>
                  <th style={{ width: 140 }}>处理阶段</th>
                  <th style={{ width: 56 }}>年份</th>
                  <th style={{ width: 56 }}>被引</th>
                  <th style={{ width: 116 }}>全文文件</th>
                </tr>
              </thead>
              <tbody>
                {papers.map((p) => (
                  <tr
                    key={p.source_id}
                    className={`row ${detailId === p.source_id ? "sel" : ""}`}
                    onClick={() => onOpenDetail(p.source_id)}
                  >
                    <td onClick={(e) => e.stopPropagation()}>
                      <input
                        type="checkbox"
                        aria-label={`选择 ${p.title}`}
                        disabled={bulkBusy}
                        checked={checked.has(p.source_id)}
                        onChange={() => toggleChecked(p.source_id)}
                      />
                    </td>
                    <td className="title-cell">
                      <button
                        className="paper-title"
                        onClick={(e) => {
                          e.stopPropagation();
                          onOpenDetail(p.source_id);
                        }}
                      >
                        {p.title}
                      </button>
                      <div className="paper-authors hint">
                        {p.authors.slice(0, 3).join(" · ") || p.source}
                      </div>
                      {p.tag && (
                        <div className="hint paper-tagline">分组：{p.tag}</div>
                      )}
                      {p.error && (
                        <div className="paper-err" title={p.error}>
                          ⚠ {fmtError(p.error)}
                        </div>
                      )}
                      {p.needs_manual && !p.has_local_file && (
                        <div className="paper-manual" title={p.manual_reason}>
                          ✋ {p.manual_reason || "建议手动补充全文"}（点击行打开详情，可从来源页下载后上传）
                        </div>
                      )}
                    </td>
                    <td>
                      <span
                        className={`status-pill status-${p.status}`}
                        title={STATUS_HELP[p.status]}
                      >
                        <StatusSteps status={p.status} />
                        {statusLabel(p.status)}
                      </span>
                    </td>
                    <td className="num">{p.year ?? "—"}</td>
                    <td className="num">{p.citations ?? "—"}</td>
                    <td
                      className="file-state"
                      title={
                        p.has_local_file
                          ? "全文文件已保存在本地"
                          : p.has_pdf
                            ? "来源提供下载链接，但文件尚未保存到本地"
                            : "尚无本地全文，可尝试获取全文或导入文件"
                      }
                    >
                      <span>{p.has_local_file ? "已保存" : "未保存"}</span>
                      {!p.has_local_file && (
                        <small>
                          {p.needs_manual
                            ? "待手动补充"
                            : p.has_pdf
                              ? "有来源链接"
                              : p.abstract_only
                                ? "仅题录/摘要"
                                : "可导入文件"}
                        </small>
                      )}
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          )}
          {!loading && papers.length < total && (
            <div className="load-more">
              <button className="ghost sm" onClick={loadMore}>
                加载更多（已显示 {papers.length} / {total} 篇）
              </button>
            </div>
          )}
        </div>
      </div>
      {view === "library" &&
        (detailId ? (
          <PaperDetail
            key={detailId}
            id={detailId}
            onClose={() => onOpenDetail(null)}
            onStartAgent={onStartAgent}
            onOpenPaper={(sid) => onOpenDetail(sid)}
            onChanged={() => {
              onChanged();
              load();
              loadTags();
            }}
          />
        ) : (
          <div className="detail-pane detail-empty">
            <div className="es-icon">🗂</div>
            <div className="es-sub">
              点击左侧论文，查看详情、精读报告与实验结构
            </div>
          </div>
        ))}

      {newGroupPrompt && (
        <TextPromptModal
          title="新建分组并移入"
          label={`将为所选 ${checked.size} 篇论文创建分组并归类。`}
          confirmText="创建并移入"
          busy={bulkBusy}
          onCancel={() => setNewGroupPrompt(false)}
          onConfirm={(name) => {
            setNewGroupPrompt(false);
            void applyBulk(name);
          }}
        />
      )}

      {deleteTargets && (
        <div className="modal-mask">
          <section
            className="modal delete-confirm"
            role="dialog"
            aria-modal="true"
            aria-labelledby="delete-title"
            onKeyDown={(e) => {
              if (e.key === "Escape" && !bulkBusy) setDeleteTargets(null);
            }}
          >
            <div className="modal-head">
              <h2 id="delete-title">
                删除所选 {deleteTargets.length} 篇论文？
              </h2>
            </div>
            <div className="modal-body">
              <p>
                将从文献库移除记录，并清理对应的本地全文、解析文本、报告与索引。这不是移出分组，删除后无法撤销。
              </p>
              <p className="hint">
                下面列出本次实际删除范围，包含切换筛选前勾选的论文。
              </p>
              <ul>
                {deleteTargets.map((p) => (
                  <li key={p.id}>{p.title}</li>
                ))}
              </ul>
            </div>
            <div className="modal-foot">
              <button
                autoFocus
                disabled={bulkBusy}
                onClick={() => setDeleteTargets(null)}
              >
                取消
              </button>
              <button
                className="danger"
                disabled={bulkBusy}
                onClick={() => void deleteSelected()}
              >
                {bulkBusy
                  ? `删除中 ${deleteProgress}/${deleteTargets.length}`
                  : "确认删除"}
              </button>
            </div>
          </section>
        </div>
      )}

      {preview && (
        <SearchResultsDialog
          preview={preview}
          onClose={() => setPreview(null)}
          onError={setErrHard}
          onIngested={(out, ingestTag, download) => void onIngested(out, ingestTag, download)}
        />
      )}
    </div>
  );
}

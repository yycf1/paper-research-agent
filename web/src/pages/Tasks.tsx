import { useCallback, useEffect, useRef, useState } from "react";
import {
  api,
  type AgentTaskBrief,
  type AgentTaskState,
  type Job,
} from "../api";
import Markdown from "../md";
import AgentRunReview from "../components/AgentRunReview";
import { OUTCOME_LABEL, exportRun } from "../runReview";
import DownloadProgress from "../components/DownloadProgress";
import { ConfirmModal } from "../components/Modal";

const STATUS: Record<string, string> = {
  running: "进行中",
  waiting_confirm: "等待确认",
  done: "执行结束",
  error: "未完成",
  interrupted: "已中断",
};

/** 状态 → 软底胶囊的语义色（CSS 里对应 .state-pill 的变体类）。 */
function statusTone(task: AgentTaskBrief): "ok" | "warn" | "err" | "muted" {
  if (task.status === "done") {
    const v = task.verification?.status ?? "unverified";
    return v === "passed" ? "ok" : v === "failed" ? "err" : "warn";
  }
  if (task.status === "error") return "err";
  if (task.status === "waiting_confirm") return "warn";
  return "muted";
}

function taskStateLabel(task: AgentTaskBrief): string {
  return task.status === "done"
    ? OUTCOME_LABEL[task.verification?.status ?? "unverified"]
    : STATUS[task.status] ?? task.status;
}

/** 相对时间：同日只看钟点、昨日标注、今年省年份——列表里扫一眼就懂。 */
function fmtWhen(ts: number): string {
  if (!ts) return "";
  const d = new Date(ts * 1000);
  const p = (n: number) => String(n).padStart(2, "0");
  const hm = `${p(d.getHours())}:${p(d.getMinutes())}`;
  const now = new Date();
  const sameDay = d.toDateString() === now.toDateString();
  const yesterday = new Date(now.getTime() - 86400_000);
  if (sameDay) return `今天 ${hm}`;
  if (d.toDateString() === yesterday.toDateString()) return `昨天 ${hm}`;
  if (d.getFullYear() === now.getFullYear()) return `${d.getMonth() + 1}月${d.getDate()}日 ${hm}`;
  return `${d.getFullYear()}-${p(d.getMonth() + 1)}-${p(d.getDate())} ${hm}`;
}

/** 下载任务行主文案：有逐篇结果时给出「成功/总数」的直接结论。 */
function downloadSummary(job: Job): { title: string; sub: string } {
  const items = Array.isArray(job.result.items) ? job.result.items : [];
  const total = Number(job.result.total) || items.length;
  const ok = items.filter((i) => i.status === "saved" || i.status === "already_saved").length;
  const failed = items.filter((i) => ["failed", "no_link", "missing"].includes(i.status)).length;
  const cooldown = items.filter((i) => i.status === "cooldown").length;
  const title = items.length
    ? `已获取全文 ${ok}/${items.length || total} 篇`
    : "获取所选全文";
  const parts = [fmtWhen(job.started_at ?? 0)];
  if (job.result.retry_of) parts.push("重试上一任务");
  if (failed) parts.push(`${failed} 篇未取得`);
  if (cooldown) parts.push(`${cooldown} 篇冷却跳过`);
  return { title, sub: parts.join(" · ") };
}

function jobRowText(job: Job): { kind: string; title: string; sub: string } {
  if (job.kind === "download_papers") {
    const s = downloadSummary(job);
    return { kind: "下载全文", title: s.title, sub: s.sub };
  }
  if (job.kind === "process_paper") {
    const stages = (job.result.stages ?? []) as { label: string; status: string; detail: string }[];
    const failedStage = stages.find((s) => s.status === "failed");
    const title = String(job.result.source_id ?? job.id);
    const parts = [fmtWhen(job.started_at ?? 0)];
    if (failedStage) parts.push(`${failedStage.label}失败`);
    else if (stages.length) parts.push(`${stages.filter((s) => s.status === "ok").length}/${stages.length} 阶段完成`);
    return { kind: "处理文献", title, sub: parts.join(" · ") };
  }
  const query = typeof job.result.query === "string" ? job.result.query : "";
  return { kind: "检索与处理", title: query || job.id, sub: fmtWhen(job.started_at ?? 0) };
}

/** 任务是否可删：进行中/等确认的记录后端会拒绝，按钮干脆不出现。 */
function deletable(status: string): boolean {
  return status !== "running" && status !== "waiting_confirm";
}

/* 轮询防抖：数据没变就返回原引用，React 不重渲染——
   否则 2.5s 一次的 setInterval 会把整页 DOM 反复重建（文本选不中、点击易被打断）。 */
function sameAgents(a: AgentTaskBrief[], b: AgentTaskBrief[]): boolean {
  if (a.length !== b.length) return false;
  return a.every((x, i) => {
    const y = b[i];
    return x.id === y.id && x.status === y.status && x.step_count === y.step_count
      && Math.abs(x.ts - y.ts) < 1
      && (x.verification?.status ?? "") === (y.verification?.status ?? "");
  });
}

function sameJobs(a: Job[], b: Job[]): boolean {
  if (a.length !== b.length) return false;
  return a.every((x, i) => {
    const y = b[i];
    return x.id === y.id && x.status === y.status && x.error === y.error
      && Math.abs((x.finished_at ?? 0) - (y.finished_at ?? 0)) < 1
      && JSON.stringify(x.result.items ?? null) === JSON.stringify(y.result.items ?? null)
      && JSON.stringify(x.result.stages ?? null) === JSON.stringify(y.result.stages ?? null);
  });
}

export default function Tasks({
  active,
  onOpenDetail,
}: {
  active: boolean;
  onOpenDetail: (id: string) => void;
}) {
  const [agents, setAgents] = useState<AgentTaskBrief[]>([]);
  const [jobs, setJobs] = useState<Job[]>([]);
  const [selected, setSelected] = useState<AgentTaskState | null>(null);
  const [error, setError] = useState("");
  const [cleanup, setCleanup] = useState<{ source_id: string; error: string }[]>([]);
  const [cleaning, setCleaning] = useState(false);
  const [demos, setDemos] = useState<AgentTaskState[]>([]);
  const [demoError, setDemoError] = useState("");
  const [confirmDel, setConfirmDel] = useState<{ kind: "agent" | "job"; id: string; label: string } | null>(null);
  const [deleting, setDeleting] = useState(false);
  const selectedId = useRef<string | null>(null);
  const detailRef = useRef<HTMLElement>(null);
  // 详情现在和列表并排显示，点选不再需要滚动；只有窄屏（单列堆叠）才滚过去
  useEffect(() => {
    if (!selected?.id) return;
    detailRef.current?.focus({ preventScroll: true });
    if (window.matchMedia("(max-width: 1100px)").matches) {
      detailRef.current?.scrollIntoView({ block: "start", behavior: "smooth" });
    }
  }, [selected?.id]);
  const openTask = async (id: string) => {
    selectedId.current = id;
    try { const data = await api.agentTask(id); if (selectedId.current === id) setSelected(data); }
    catch (e) { if (selectedId.current === id) setError(String(e)); }
  };
  const load = useCallback(async () => {
    const results = await Promise.allSettled([api.agentTasks(), api.jobs(), api.pendingCleanup()]);
    const [rAgents, rJobs, rCleanup] = results;
    if (rAgents.status === "fulfilled") {
      const next = rAgents.value.tasks;
      setAgents((prev) => (sameAgents(prev, next) ? prev : next));
    }
    if (rJobs.status === "fulfilled") {
      const next = rJobs.value.jobs.slice().reverse();
      setJobs((prev) => (sameJobs(prev, next) ? prev : next));
    }
    if (rCleanup.status === "fulfilled") {
      const next = rCleanup.value.items;
      setCleanup((prev) => (JSON.stringify(prev) === JSON.stringify(next) ? prev : next));
    }
    const unavailable = results.some((r) => r.status === "rejected");
    setError((prev) => (unavailable !== !!prev ? (unavailable ? "部分任务记录暂时不可用，请重试刷新。" : "") : prev));
  }, []);
  // Fetching on workspace activation synchronizes with the server; updates happen after await.
  useEffect(() => {
    if (!active) return;
    // eslint-disable-next-line react/set-state-in-effect -- load updates only after awaiting the API.
    void load();
    const timer = setInterval(load, 2500);
    return () => clearInterval(timer);
  }, [active, load]);
  useEffect(() => {
    if (active) void api.agentDemos().then(d => { setDemos(d.demos); setDemoError(""); })
      .catch(() => setDemoError("演示回放暂时不可用。"));
  }, [active]);
  useEffect(() => {
    if (
      !active ||
      !selected ||
      !["running", "waiting_confirm"].includes(selected.status)
    )
      return;
    const timer = setInterval(
      () =>
        api
          .agentTask(selected.id)
          .then(data => { if (selectedId.current === data.id) setSelected(data); })
          .catch(() => {}),
      1500,
    );
    return () => clearInterval(timer);
  }, [active, selected]);
  const decide = async (approve: boolean) => {
    if (!selected) return;
    try {
      await api.agentConfirm(selected.id, approve);
      setSelected(await api.agentTask(selected.id));
      void load();
    } catch (e) {
      setError(String(e));
    }
  };
  const doDelete = async () => {
    if (!confirmDel) return;
    setDeleting(true);
    try {
      if (confirmDel.kind === "agent") {
        await api.deleteAgentTask(confirmDel.id);
        if (selectedId.current === confirmDel.id) {
          selectedId.current = null;
          setSelected(null);
        }
      } else {
        await api.deleteJob(confirmDel.id);
      }
      setConfirmDel(null);
      setError("");
      await load();
    } catch (e) {
      setError(String(e));
    } finally {
      setDeleting(false);
    }
  };
  /** 当前详情是否来自真实任务列表（演示回放是只读资料，不提供删除）。 */
  const selectedFromList = !!selected && agents.some((a) => a.id === selected.id);
  return (
    <section className="tasks-page">
      <div className="workspace-heading">
        <div>
          <span className="eyebrow">TASK CENTER</span>
          <h1>任务中心</h1>
        </div>
        <button onClick={load}>刷新记录</button>
      </div>
      {error && (
        <div className="local-error" role="alert">
          {error}
        </div>
      )}
      {/* 左：研究任务列表（一列到底）  右：详情 + 文献处理记录 */}
      <div className="task-columns">
        <aside className="task-list-col" aria-label="研究任务列表">
          <div className="card-heading">
            <h2>研究任务</h2>
            <span className="hint">{agents.length} 条</span>
          </div>
          {!!agents.length && <div className="task-list">
            {agents.map((task) => (
              <div className="task-item" key={task.id}>
                <button
                  className="task-row"
                  aria-pressed={selected?.id === task.id}
                  onClick={() => void openTask(task.id)}
                >
                  <span className="task-row-main">
                    <strong title={task.task}>{task.task}</strong>
                    <small>
                      {fmtWhen(task.ts)} · {task.step_count} 步
                    </small>
                  </span>
                  <span className={`state-pill state-pill--${statusTone(task)}`}>
                    {taskStateLabel(task)}
                  </span>
                </button>
                {deletable(task.status) && (
                  <button
                    className="row-del"
                    title="删除这条任务记录"
                    aria-label={`删除任务：${task.task}`}
                    onClick={(e) => {
                      e.stopPropagation();
                      setConfirmDel({ kind: "agent", id: task.id, label: task.task });
                    }}
                  >
                    ✕
                  </button>
                )}
              </div>
            ))}
          </div>}
          {!agents.length && (
            <div className="task-empty">
              <p className="empty-copy">
                还没有你的研究任务。到「研究助手」打开「执行操作」发起一次；下面两条是示例，看看任务的验收和用量长什么样。
              </p>
              <div className="demo-block">
                <div className="card-heading">
                  <h3>看看研究助手能做什么</h3>
                </div>
                {demoError && <p className="hint">{demoError}</p>}
                {!demos.length && !demoError && <p className="hint">演示记录暂未生成。</p>}
                <div className="demo-grid">
                  {demos.map((demo) => (
                    <button
                      className="demo-card"
                      key={demo.id}
                      aria-pressed={selected?.id === demo.id}
                      onClick={() => {
                        selectedId.current = demo.id;
                        setSelected(demo);
                      }}
                    >
                      <span className={`outcome-tag outcome-${demo.verification?.status ?? "unverified"}`}>
                        {OUTCOME_LABEL[demo.verification?.status ?? "unverified"]}
                      </span>
                      <strong>{demo.task}</strong>
                      <small>{demo.step_count} 个工具步骤 · {demo.telemetry?.call_count ?? 0} 次调用</small>
                    </button>
                  ))}
                </div>
              </div>
            </div>
          )}
        </aside>

        <div className="task-main-col">
          {selected ? (
            <section className="surface-card task-detail" ref={detailRef} tabIndex={-1} aria-label="研究任务详情">
              <div className="card-heading">
                <h2>{selected.task}</h2>
                <div className="task-actions">
                  <button onClick={() => exportRun(selected)}>导出记录</button>
                  {selectedFromList && deletable(selected.status) && (
                    <button
                      className="danger sm"
                      onClick={() => setConfirmDel({ kind: "agent", id: selected.id, label: selected.task })}
                    >
                      删除记录
                    </button>
                  )}
                  <button onClick={() => { selectedId.current = null; setSelected(null); }}>收起</button>
                </div>
              </div>
              {selected.allowed_paper_ids && (
                <p className="scope-caption">
                  论文范围：{selected.allowed_paper_ids.join("、")}
                </p>
              )}
              {selected.pending_confirm && (
                <div className="confirm-card">
                  <strong>操作需要确认</strong>
                  {selected.pending_confirm.titles.map((title) => (
                    <p key={title}>{title}</p>
                  ))}
                  <button className="primary" onClick={() => decide(true)}>
                    同意执行
                  </button>
                  <button onClick={() => decide(false)}>拒绝</button>
                </div>
              )}
              <AgentRunReview task={selected} />
              {selected.answer && <div className="run-answer"><h3>研究结果</h3><Markdown text={selected.answer} /></div>}
              {selected.error && <div className="err">{selected.error}</div>}
            </section>
          ) : (
            <section className="surface-card task-detail-empty">
              <span className="es-icon" aria-hidden>☰</span>
              <h2>选一条任务看详情</h2>
              <p className="hint">目标验收、调用用量、来源与执行过程都在这一栏显示。</p>
            </section>
          )}

          <section className="surface-card">
            <div className="card-heading">
              <h2>文献处理</h2>
              <span className="hint">{jobs.length} 条 · 处理记录持久保存，重启后仍可回看</span>
            </div>
            {!!cleanup.length && (
              <div className="cleanup-banner" role="status">
                <p>
                  <strong>有 {cleanup.length} 条待清理的删除产物</strong>
                  —— 论文记录已移除，残留索引已从问答范围排除，恢复后可重试清理。
                </p>
                {cleanup.map((row) => (
                  <p key={row.source_id} className="hint">
                    {row.source_id}
                    <small> {row.error}</small>
                  </p>
                ))}
                <button
                  className="ghost sm"
                  disabled={cleaning}
                  onClick={async () => {
                    setCleaning(true);
                    try { await api.retryCleanup(); await load(); }
                    catch (e) { setError(String(e)); }
                    finally { setCleaning(false); }
                  }}
                >
                  {cleaning ? "清理中…" : "重试清理"}
                </button>
              </div>
            )}
            {!jobs.length && (
              <p className="empty-copy">
                尚无处理记录。导入论文后在阅读页点「一键处理」，或勾选多篇批量处理；
                全文下载与解析进度会显示在这里。
              </p>
            )}
            {jobs.map((job) => {
              const stages = (job.result.stages ?? []) as {
                stage: string;
                label: string;
                status: string;
                detail: string;
              }[];
              const failed =
                stages.some((s) => s.status === "failed") ||
                (job.kind === "download_papers" &&
                  Array.isArray(job.result.items) &&
                  job.result.items.some((item) =>
                    ["failed", "missing", "no_link", "interrupted"].includes(item.status),
                  ));
              const row = jobRowText(job);
              const tone = job.status === "running" ? "muted" : failed ? "err" : "ok";
              const label = job.status === "running"
                ? "进行中"
                : failed
                  ? job.kind === "download_papers"
                    ? "部分未取得全文"
                    : "处理未完成"
                  : job.status === "interrupted"
                    ? STATUS[job.status]
                    : "已完成";
              return (
                <div className="job-item" key={job.id}>
                  <details className="processing-record">
                    <summary>
                      <span className="job-kind">{row.kind}</span>
                      <span className="job-row-main">
                        <strong>{row.title}</strong>
                        <small>{row.sub}</small>
                      </span>
                      <span className={`state-pill state-pill--${tone}`}>{label}</span>
                    </summary>
                    <div className="task-body">
                      {job.kind === "download_papers" && (
                        <DownloadProgress job={job} onOpenDetail={onOpenDetail} onRetried={() => void load()} />
                      )}
                      {stages.map((s) => (
                        <p key={s.stage}>
                          {s.label} ·{" "}
                          {s.status === "ok"
                            ? "完成"
                            : s.status === "skipped"
                              ? "已复用"
                              : s.status === "failed"
                                ? "失败"
                                : "进行中"}
                          <small>{s.detail}</small>
                        </p>
                      ))}
                      {job.error && <p className="err">{job.error}</p>}
                      {typeof job.result.source_id === "string" && (
                        <button
                          onClick={() => onOpenDetail(String(job.result.source_id))}
                        >
                          查看论文 →
                        </button>
                      )}
                    </div>
                  </details>
                  {deletable(job.status) && (
                    <button
                      className="row-del"
                      title="删除这条处理记录"
                      aria-label={`删除处理记录：${row.title}`}
                      onClick={() => setConfirmDel({ kind: "job", id: job.id, label: row.title })}
                    >
                      ✕
                    </button>
                  )}
                </div>
              );
            })}
          </section>
        </div>
      </div>

      {confirmDel && (
        <ConfirmModal
          title={confirmDel.kind === "agent" ? "删除这条任务记录？" : "删除这条处理记录？"}
          confirmText="删除记录"
          danger
          busy={deleting}
          busyText="删除中…"
          onCancel={() => setConfirmDel(null)}
          onConfirm={() => void doDelete()}
        >
          {confirmDel.kind === "agent" ? (
            <p>
              「{confirmDel.label}」的任务轨迹将从磁盘移除，之后无法再回看执行过程。
              已入库的论文与处理产物不受影响。
            </p>
          ) : (
            <p>
              「{confirmDel.label}」的记录将从列表移除；已下载的文件与论文状态不受影响。
            </p>
          )}
        </ConfirmModal>
      )}
    </section>
  );
}

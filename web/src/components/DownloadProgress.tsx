import { useState } from "react";
import { api, type DownloadItem, type Job } from "../api";

const LABELS: Record<DownloadItem["status"], string> = {
  pending: "等待下载",
  running: "正在下载",
  saved: "全文已保存",
  already_saved: "本地已有全文",
  no_link: "没有全文链接",
  failed: "下载失败",
  cooldown: "冷却中 · 本轮跳过",
  missing: "记录已移除",
  interrupted: "下载已中断",
  dropped: "未取得全文 · 已撤销题录",
};

export default function DownloadProgress({
  job,
  onOpenDetail,
  onRetried,
}: {
  job: Job;
  onOpenDetail: (id: string) => void;
  onRetried?: (job: Job) => void;
}) {
  const [retrying, setRetrying] = useState(false);
  const [error, setError] = useState("");
  const items = (job.result.items ?? []) as DownloadItem[];
  const count = (statuses: string[]) =>
    items.filter((item) => statuses.includes(item.status)).length;
  return (
    <section className="download-progress" aria-label="所选论文下载进度">
      <div className="card-heading">
        <strong>
          {job.status === "running"
            ? "正在下载所选论文"
            : ["error", "interrupted"].includes(job.status)
              ? "下载任务中断"
              : "所选论文下载结果"}
        </strong>
        <span className="hint">
          {Number(job.result.completed ?? 0)} /{" "}
          {Number(job.result.total ?? items.length)}
        </span>
      </div>
      <p className="hint">
        全文已保存 {count(["saved", "already_saved"])} · 无链接{" "}
        {count(["no_link"])} · 未下载成功 {count(["failed", "missing", "interrupted"])}
        {count(["cooldown"]) > 0 && <> · 冷却跳过 {count(["cooldown"])}</>}
        {count(["dropped"]) > 0 && <> · 已撤销空壳记录 {count(["dropped"])}</>}
        。下载完成后可进入论文开始解析与精读。
      </p>
      {items.some((item) => item.needs_manual) && (
        <p className="hint">
          标有「去补充」的条目已判定自动获取无望（无开放副本或来源拒绝）——打开详情可从来源页下载后上传。
        </p>
      )}
      {job.error && <p className="err">{job.error}</p>}
      {error && <p className="err" role="alert">{error}</p>}
      {onRetried && job.status !== "running" && count(["failed", "no_link", "cooldown", "interrupted", "pending", "running"]) > 0 && (
        <button disabled={retrying} onClick={async () => {
          setRetrying(true); setError("");
          try { onRetried(await api.retryDownload(job.id)); }
          catch (e) { setError(String(e)); }
          finally { setRetrying(false); }
        }}>{retrying ? "提交重试中…" : "仅重试未完成项（绕过冷却）"}</button>
      )}
      <ul>
        {items.map((item) => (
          <li key={item.source_id}>
            <div>
              <button
                className="paper-title"
                onClick={() => onOpenDetail(item.source_id)}
              >
                {item.title || item.source_id}
              </button>
              <small>{item.detail}</small>
              {item.action && <small>{item.action}</small>}
              {item.needs_manual && (
                <button className="link-sm manual-link" onClick={() => onOpenDetail(item.source_id)} title={item.manual_reason}>
                  去补充全文 →
                </button>
              )}
              {!!item.attempts?.length && <details><summary>查看来源请求记录</summary>{item.attempts.map((attempt, i) => <p key={i} className="hint">{attempt}</p>)}</details>}
            </div>
            <span className={`download-state ${item.status}`}>
              {LABELS[item.status]}
            </span>
          </li>
        ))}
      </ul>
    </section>
  );
}

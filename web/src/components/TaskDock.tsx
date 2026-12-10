import { useEffect, useState } from "react";
import { api, type Job } from "../api";

const RECENT_MS = 30 * 60 * 1000; // 失败与完成只看最近 30 分钟，避免历史噪音常驻

type Tally = { running: number; failed: number; done: number };

function tally(jobs: Job[], now: number): Tally {
  let running = 0, failed = 0, done = 0;
  for (const j of jobs) {
    if (j.status === "running") { running += 1; continue; }
    const finished = j.finished_at ? j.finished_at * 1000 : 0;
    if (!finished || now - finished > RECENT_MS) continue;
    if (j.status === "error") failed += 1;
    else if (j.status === "done") done += 1;
  }
  return { running, failed, done };
}

/**
 * 底部处理状态条。
 *
 * 解决的问题：处理阶段原来只在论文详情页或「任务」页可见，批量处理时得反复进出。
 * 这里做成一条随时可瞥的状态，只在真有活动时出现（没有任务就完全不渲染），
 * 所以不会变成常驻噪音。
 */
export default function TaskDock({ onOpen }: { onOpen: () => void }) {
  const [stat, setStat] = useState<Tally | null>(null);

  useEffect(() => {
    let live = true;
    const tick = () => {
      void api.jobs()
        .then(d => { if (live) setStat(tally(d.jobs, Date.now())); })
        .catch(() => { /* 静默：状态条不该弹错误 */ });
    };
    tick();
    const id = setInterval(tick, 6000);
    return () => { live = false; clearInterval(id); };
  }, []);

  if (!stat || (!stat.running && !stat.failed)) return null;

  return (
    <button type="button" className={`task-dock${stat.failed ? " has-fail" : ""}`} onClick={onOpen}
      title="查看任务详情">
      <span className={`task-dock-dot${stat.running ? " live" : ""}`} aria-hidden />
      <span className="task-dock-text">
        {stat.running > 0 && <><strong>{stat.running}</strong> 项处理中</>}
        {stat.failed > 0 && <>{stat.running > 0 ? " · " : ""}<span className="task-dock-fail">{stat.failed} 项失败</span></>}
        {!stat.running && stat.done > 0 && <>{stat.failed > 0 ? " · " : ""}{stat.done} 项已完成</>}
      </span>
      <span className="task-dock-more">查看</span>
    </button>
  );
}

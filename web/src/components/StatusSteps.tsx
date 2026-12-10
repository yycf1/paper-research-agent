/**
 * 四段进度条：把生命周期状态压成「看得见的进度」，让列表可以横扫比较。
 *
 * 段序 = 下载 → 解析 → 分析（实验+报告）→ 索引。
 * 颜色不单独定义，用 currentColor 继承外层 .status-pill 的语义色，
 * 这样 6 个状态的配色规则仍然只有 base.css 那一份。
 */
const FILLED: Record<string, number> = {
  discovered: 0,
  downloaded: 1,
  parsed: 2,
  analyzed: 3,
  indexed: 4,
  download_failed: 0,
};

export default function StatusSteps({ status }: { status: string }) {
  const filled = FILLED[status] ?? 0;
  return (
    <span className="status-steps" aria-hidden>
      {[0, 1, 2, 3].map(i => (
        <i key={i} className={i < filled ? "on" : ""} />
      ))}
    </span>
  );
}

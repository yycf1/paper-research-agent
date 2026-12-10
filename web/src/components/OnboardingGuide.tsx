import { useEffect, useState } from "react";

export interface OnboardState {
  /** settings.has_key：模型能力（提取/问答/检索）是否可用 */
  hasKey: boolean;
  /** 已导入的文献数（summary.total） */
  totalPapers: number;
  /** 是否已有可问答的索引（summary.vector_chunks > 0） */
  indexed: boolean;
  /** 是否已经提出过至少一次问题（存在研究对话） */
  askedOnce: boolean;
  uploading: boolean;
}

const DISMISS_KEY = "pa-onboard-dismissed";

/**
 * 研究准备清单：从「空库三步卡」升级为状态驱动的常驻清单。
 * 每一步按真实工作区状态自动打勾（模型 → 文献 → 索引 → 第一次提问），
 * 全部完成后整卡消失；用户也可以手动收起，收起状态持久化、不再出现。
 */
export default function OnboardingGuide({
  state,
  onUpload,
  onDiscover,
  onOpenSettings,
  onAsk,
}: {
  state: OnboardState;
  onUpload: (file: File) => void;
  onDiscover?: () => void;
  onOpenSettings?: () => void;
  onAsk?: () => void;
}) {
  const [dismissed, setDismissed] = useState(() => localStorage.getItem(DISMISS_KEY) === "1");
  /** 用户手动展开过 → 保持展开；null = 跟随自动策略（完成度 ≥3 时收成摘要条） */
  const [manualExpand, setManualExpand] = useState<boolean | null>(null);
  const allDone = state.hasKey && state.totalPapers > 0 && state.indexed && state.askedOnce;
  // 收起状态只在挂载时读一次；若全部完成，卡片自动退场，无需清理 localStorage
  const show = !allDone && !dismissed;
  // localStorage 跨主题/重载持久化：勾选进度变化时同步一次（避免「收起后完成也不出现」之外的状态漂移）
  useEffect(() => {
    if (dismissed) localStorage.setItem(DISMISS_KEY, "1");
  }, [dismissed]);
  if (!show) return null;

  const steps: {
    no: string;
    done: boolean;
    title: string;
    desc: string;
    actions?: React.ReactNode;
  }[] = [
    {
      no: "01",
      done: state.hasKey,
      title: "配置模型",
      desc: "提取精读报告、问答和语义检索需要模型 Key；Key 只保存在你自己的服务器上。",
      actions: !state.hasKey && onOpenSettings && (
        <div className="onboard-actions">
          <button className="primary sm" onClick={onOpenSettings}>配置模型 →</button>
        </div>
      ),
    },
    {
      no: "02",
      done: state.totalPapers > 0,
      title: "导入文献",
      desc: "上传本地 PDF / DOCX；也可以按主题去检索公开学术来源，保存后自动下载全文。",
      actions: (
        <div className="onboard-actions">
          <label className="btn-outline upload-btn">
            {state.uploading ? "导入中…" : "上传 PDF/DOCX"}
            <input
              type="file"
              accept=".pdf,.docx"
              hidden
              disabled={state.uploading}
              aria-label="导入 PDF 或 DOCX"
              onChange={(e) => {
                const file = e.target.files?.[0];
                if (file) onUpload(file);
                e.currentTarget.value = "";
              }}
            />
          </label>
          {onDiscover && <button className="secondary sm" onClick={onDiscover}>去发现论文</button>}
        </div>
      ),
    },
    {
      no: "03",
      done: state.indexed,
      title: "处理并建索引",
      desc: state.totalPapers > 0
        ? "打开任一篇论文点「一键处理」，或勾选多篇批量处理；完成后即可按原文回答。"
        : "导入第一篇后可用：在阅读页点「一键处理」，解析、报告、索引一条龙完成。",
      actions: state.totalPapers > 0 && !state.indexed && null,
    },
    {
      no: "04",
      done: state.askedOnce,
      title: "提出第一个问题",
      desc: "到「研究助手」基于原文提问，结论带章节和页码；选中多篇论文会自动进入对比。",
      actions: !state.askedOnce && onAsk && (
        <div className="onboard-actions">
          <button className="secondary sm" onClick={onAsk}>去研究助手 →</button>
        </div>
      ),
    },
  ];
  const doneCount = steps.filter((s) => s.done).length;
  const remaining = steps.filter((s) => !s.done);
  // 核心链路基本走通（≥3 步）后，大卡片退成一行的摘要条：清单不该一直压着首屏
  const collapsed = manualExpand === null ? doneCount >= 3 : !manualExpand;
  if (collapsed) {
    return (
      <div className="onboard onboard-strip" aria-label="研究准备清单（已折叠）">
        <strong>研究准备清单</strong>
        <span>已完成 {doneCount}/{steps.length}</span>
        {remaining.length > 0 && (
          <span className="hint">还差：{remaining.map((s) => s.title).join("、")}</span>
        )}
        <button className="ghost sm onboard-expand" onClick={() => setManualExpand(true)}>
          展开
        </button>
      </div>
    );
  }

  return (
    <div className="onboard" aria-label="研究准备清单">
      <div className="onboard-head">
        <h3>研究准备清单</h3>
        <p>已完成 {doneCount}/{steps.length}</p>
        <button
          className="ghost sm onboard-dismiss"
          onClick={() => setDismissed(true)}
          title="收起后不再显示"
        >
          收起
        </button>
      </div>
      <ol className="onboard-steps">
        {steps.map((s) => (
          <li key={s.no} className={s.done ? "done" : ""}>
            <span className="onboard-no" aria-hidden>{s.done ? "✓" : s.no}</span>
            <div>
              <strong>{s.title}</strong>
              {s.done && <em className="onboard-done-tag">已完成</em>}
              <p>{s.desc}</p>
              {s.actions}
            </div>
          </li>
        ))}
      </ol>
    </div>
  );
}

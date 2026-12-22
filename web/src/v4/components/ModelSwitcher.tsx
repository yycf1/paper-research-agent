import { useState, useRef, useEffect } from "react";
import { AlertTriangle, Check, ChevronDown, RefreshCw, Settings2 } from "lucide-react";
import type { FavoriteModel, ModelErrorInfo } from "../types";

export function ModelSwitcherDropdown({
  activeModel,
  models,
  onSelect,
  onOpenSettings,
  compact = false,
  align = "right",
  dropUp = false,
}: {
  activeModel: string;
  models: FavoriteModel[];
  onSelect: (modelId: string) => void;
  onOpenSettings: () => void;
  compact?: boolean;
  align?: "left" | "right";
  dropUp?: boolean;
}) {
  const [open, setOpen] = useState(false);
  const [customModel, setCustomModel] = useState("");
  const boxRef = useRef<HTMLDivElement>(null);

  useEffect(() => {
    const close = (e: MouseEvent) => {
      if (boxRef.current && !boxRef.current.contains(e.target as Node)) setOpen(false);
    };
    document.addEventListener("mousedown", close);
    return () => document.removeEventListener("mousedown", close);
  }, []);

  const current = models.find((m) => m.id === activeModel);

  const handleAddCustom = () => {
    const trimmed = customModel.trim();
    if (!trimmed) return;
    onSelect(trimmed);
    setCustomModel("");
    setOpen(false);
  };

  return (
    <div ref={boxRef} className="relative inline-block">
      <button
        type="button"
        onClick={() => setOpen((v) => !v)}
        className={`inline-flex items-center gap-1 rounded-lg transition-colors cursor-pointer pd-row-hover ${
          compact ? "px-2 py-1 text-xs" : "px-2.5 py-1.5 text-xs"
        }`}
        style={{ color: "var(--ink-secondary)" }}
        title="切换模型"
      >
        <span className="max-w-[160px] truncate font-medium">{current?.label || activeModel || "选择模型"}</span>
        <ChevronDown className="w-3.5 h-3.5 shrink-0 opacity-60" />
      </button>

      {open && (
        <div
          className={`v4-float v4-fade-in absolute ${align === "left" ? "left-0" : "right-0"} ${
            dropUp ? "bottom-full mb-1.5" : "mt-1.5"
          } w-64 rounded-xl p-1.5 z-50`}
        >
          <div className="px-2.5 py-1.5 flex items-center justify-between text-[11px]" style={{ color: "var(--ink-muted)" }}>
            <span>选择模型</span>
            <button
              type="button"
              onClick={() => {
                setOpen(false);
                onOpenSettings();
              }}
              className="inline-flex items-center gap-1 hover:underline cursor-pointer"
              style={{ color: "var(--accent)" }}
            >
              <Settings2 className="w-3 h-3" />
              设置
            </button>
          </div>

          <div className="max-h-52 overflow-y-auto space-y-0.5 py-0.5">
            {models.map((m) => {
              const selected = m.id === activeModel;
              return (
                <button
                  key={m.id}
                  type="button"
                  onClick={() => {
                    onSelect(m.id);
                    setOpen(false);
                  }}
                  className="w-full flex items-center justify-between gap-2 px-2.5 py-1.5 rounded-lg text-left text-xs pd-row-hover cursor-pointer"
                  style={{
                    background: selected ? "var(--bg-active)" : undefined,
                    color: "var(--ink-primary)",
                  }}
                >
                  <div className="min-w-0 flex-1">
                    <div className="font-medium truncate flex items-center gap-1.5">
                      <span>{m.label || m.id}</span>
                      {m.status === "expired" && (
                        <span className="text-[10px] px-1.5 py-0.5 rounded bg-rose-500/15 text-rose-600 dark:text-rose-400">
                          不可用
                        </span>
                      )}
                    </div>
                  </div>
                  {selected && <Check className="w-3.5 h-3.5 shrink-0" />}
                </button>
              );
            })}
          </div>

          <div className="mt-1 pt-1.5 border-t px-1 pb-0.5" style={{ borderColor: "var(--border-subtle)" }}>
            <div className="flex items-center gap-1">
              <input
                type="text"
                value={customModel}
                onChange={(e) => setCustomModel(e.target.value)}
                onKeyDown={(e) => {
                  if (e.key === "Enter") {
                    e.preventDefault();
                    handleAddCustom();
                  }
                }}
                placeholder="输入其他模型名…"
                className="flex-1 text-xs px-2 py-1.5 rounded-lg border outline-none"
                style={{
                  background: "var(--bg-canvas)",
                  borderColor: "var(--border-subtle)",
                  color: "var(--ink-primary)",
                }}
              />
              <button
                type="button"
                onClick={handleAddCustom}
                className="pd-btn-primary px-2.5 py-1.5 rounded-lg text-xs font-medium"
              >
                切换
              </button>
            </div>
          </div>
        </div>
      )}
    </div>
  );
}

export function ExpiredModelBanner({
  error,
  onSwitchAndRetry,
  onOpenSettings,
}: {
  error: ModelErrorInfo;
  onSwitchAndRetry: (modelId: string) => void;
  onOpenSettings: () => void;
}) {
  const titleMap: Record<string, string> = {
    model_expired: `模型 ${error.model} 已失效或不可用`,
    insufficient_quota: `模型 ${error.model} 额度不足`,
    auth_failed: `API Key 验证失败`,
    rate_limited: `模型 ${error.model} 请求受限`,
    network_error: `无法连接模型接口`,
  };

  return (
    <div className="v4-fade-in rounded-xl border border-amber-500/35 bg-amber-500/10 p-3.5 text-xs space-y-2.5">
      <div className="flex items-start gap-2.5">
        <AlertTriangle className="w-4 h-4 text-amber-600 dark:text-amber-400 shrink-0 mt-0.5" />
        <div className="space-y-1 flex-1 min-w-0">
          <div className="font-medium">{titleMap[error.code] || `模型 ${error.model} 暂不可用`}</div>
          <p className="leading-relaxed" style={{ color: "var(--ink-secondary)" }}>
            {error.message}
          </p>
        </div>
      </div>

      <div className="flex flex-wrap items-center gap-1.5 pl-6">
        {error.fallback_models.slice(0, 4).map((m) => (
          <button
            key={m.id}
            type="button"
            onClick={() => onSwitchAndRetry(m.id)}
            className="pd-btn-primary px-2.5 py-1.5 rounded-lg text-xs font-medium"
          >
            改用 {m.label || m.id} 重试
          </button>
        ))}
        <button
          type="button"
          onClick={() => onSwitchAndRetry(error.model)}
          className="inline-flex items-center gap-1 px-2.5 py-1.5 rounded-lg border text-xs cursor-pointer"
          style={{ borderColor: "var(--border-strong)", background: "var(--bg-surface)" }}
        >
          <RefreshCw className="w-3 h-3" />
          重试
        </button>
        <button
          type="button"
          onClick={onOpenSettings}
          className="inline-flex items-center gap-1 px-2.5 py-1.5 rounded-lg border text-xs cursor-pointer"
          style={{ borderColor: "var(--border-strong)", background: "var(--bg-surface)", color: "var(--ink-secondary)" }}
        >
          <Settings2 className="w-3 h-3" />
          去设置
        </button>
      </div>
    </div>
  );
}

import { useCallback, useEffect, useState } from "react";
import { api, type ModelProtocol, type SettingsView } from "../api";
import { applyTheme, currentTheme, type Theme } from "../theme";

/** 端点预设。Anthropic 的模型名由用户按服务商配置填写。 */
const PRESETS: { label: string; base_url: string; model: string }[] = [
  { label: "智谱 GLM", base_url: "https://open.bigmodel.cn/api/paas/v4", model: "GLM-4.7" },
  { label: "DeepSeek", base_url: "https://api.deepseek.com/v1", model: "deepseek-chat" },
  { label: "Moonshot Kimi", base_url: "https://api.moonshot.cn/v1", model: "kimi-k2-0905-preview" },
  { label: "通义千问", base_url: "https://dashscope.aliyuncs.com/compatible-mode/v1", model: "qwen-plus" },
  { label: "OpenAI", base_url: "https://api.openai.com/v1", model: "gpt-4o-mini" },
];
const ANTHROPIC_PRESETS = [{ label: "Anthropic", base_url: "https://api.anthropic.com", model: "" }];

export default function SettingsModal({
  onClose,
  onSaved,
  onOpenChangePassword,
  onLogout,
}: {
  onClose: () => void;
  onSaved: () => void;
  /** 账号操作收进设置：点了之后由父组件切换到改密弹窗；不传则不显示该按钮。 */
  onOpenChangePassword?: () => void;
  onLogout?: () => void;
}) {
  const [view, setView] = useState<SettingsView | null>(null);
  const [protocol, setProtocol] = useState<ModelProtocol>("openai");
  const [baseUrl, setBaseUrl] = useState("");
  const [model, setModel] = useState("");
  /** 每个厂商最近一次用过的模型：切走再切回来时还原，而不是套预设默认值。 */
  const [modelsByBase, setModelsByBase] = useState<Record<string, string>>({});
  const [apiKey, setApiKey] = useState(""); // 留空 = 保持已存 Key
  const [theme, setTheme] = useState<Theme>(currentTheme());
  const [notesIn, setNotesIn] = useState(true);
  const [testing, setTesting] = useState(false);
  const [testOut, setTestOut] = useState<{ ok: boolean; message: string } | null>(null);
  const [saving, setSaving] = useState(false);
  const [savedNote, setSavedNote] = useState("");
  const [err, setErr] = useState("");

  useEffect(() => {
    api
      .settings()
      .then((s) => {
        setView(s);
        setProtocol(s.protocol ?? "openai");
        setBaseUrl(s.base_url);
        setModel(s.model);
        setModelsByBase(s.base_url ? { [s.base_url]: s.model } : {});
        setNotesIn(s.notes_in_retrieval !== false);
        if (!localStorage.getItem("pa-theme") && s.theme) {
          applyTheme(s.theme); // 新设备：跟随后端持久化的主题
          setTheme(s.theme);
        }
      })
      .catch((e) => setErr(String(e)));
  }, []);

  // Esc 关闭：设置弹窗是轻量中断，键盘可达性顺手补上
  useEffect(() => {
    const onKey = (e: KeyboardEvent) => e.key === "Escape" && onClose();
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [onClose]);

  const presets = protocol === "anthropic" ? ANTHROPIC_PRESETS : PRESETS;
  const activePreset = presets.find((p) => p.base_url === baseUrl.trim());
  const isSavedProtocol = !!view && protocol === (view.protocol ?? "openai");

  function changeProtocol(next: ModelProtocol) {
    const matchesSaved = view && next === (view.protocol ?? "openai");
    setProtocol(next);
    setBaseUrl(matchesSaved ? view.base_url : next === "anthropic" ? ANTHROPIC_PRESETS[0].base_url : "");
    setModel(matchesSaved ? view.model : "");
    setApiKey("");
    setSavedNote("");
    setTestOut(null);
    setErr("");
  }

  const applyPreset = (p: (typeof PRESETS)[number]) => {
    const here = baseUrl.trim();
    // 先把当前厂商实际在用的模型记下来，再切走；
    // 切回来时优先还原它，只有从没配过的厂商才用预设默认模型。
    const remembered = here ? { ...modelsByBase, [here]: model } : modelsByBase;
    setModelsByBase(remembered);
    setBaseUrl(p.base_url);
    setModel(remembered[p.base_url] ?? p.model);
    setSavedNote("");
    setTestOut(null);
  };

  const doTest = useCallback(async () => {
    setTesting(true);
    setTestOut(null);
    setErr("");
    try {
      const out = await api.testSettings({
        protocol,
        base_url: baseUrl.trim(),
        model: model.trim(),
        api_key: apiKey.trim() || null, // null → 后端用已存/环境 Key
      });
      setTestOut(out);
    } catch (e) {
      setTestOut({ ok: false, message: String(e) });
    } finally {
      setTesting(false);
    }
  }, [baseUrl, model, apiKey, protocol]);

  const doSave = async () => {
    setSaving(true);
    setErr("");
    try {
      const out = await api.saveSettings({
        protocol,
        base_url: baseUrl.trim(),
        model: model.trim(),
        api_key: apiKey.trim() || null,
        theme, // 主题点选时已即时生效，保存只是持久化到后端
        notes_in_retrieval: notesIn,
      });
      setView(v => ({
        ...v, protocol, base_url: baseUrl.trim(), model: model.trim(),
        has_key: out.has_key, api_key_masked: out.api_key_masked, theme, notes_in_retrieval: notesIn,
      }));
      setApiKey("");
      setSavedNote(
        out.has_key
          ? "已保存，立即生效（后续请求即用新配置，无需重启）。"
          : "已保存端点，但还没有 Key——对话/Agent 功能在填入 Key 前不可用。",
      );
      onSaved();
    } catch (e) {
      setErr(String(e));
    } finally {
      setSaving(false);
    }
  };

  return (
    <div className="modal-mask">
      <div className="modal settings-modal" role="dialog" aria-modal="true" aria-label="设置">
        <div className="modal-head">
          <div>
            <div className="settings-title">设置</div>
            <div className="hint">设置对话模型的接口地址与 API Key</div>
          </div>
          <button className="modal-x" onClick={onClose} aria-label="关闭" title="关闭（Esc）">✕</button>
        </div>

        <div className="settings-body">
          <div className="field-label">外观主题</div>
          <div className="theme-row">
            {([
              { k: "dark", name: "深色", desc: "暗色面板，适合长时间阅读", swatch: ["#0f1115", "#171a21", "#4f8cff"] },
              { k: "light", name: "浅色", desc: "白底黑字，明亮清爽", swatch: ["#f4f6fa", "#ffffff", "#3b7cf0"] },
            ] as { k: Theme; name: string; desc: string; swatch: string[] }[]).map((t) => (
              <div
                key={t.k}
                className={`theme-chip ${theme === t.k ? "on" : ""}`}
                onClick={() => {
                  setTheme(t.k);
                  applyTheme(t.k); // 即时生效，保存时持久化
                }}
              >
                <span className="theme-swatch">
                  {t.swatch.map((c) => <i key={c} style={{ background: c }} />)}
                </span>
                <span>
                  <div className="theme-name">{t.name}</div>
                  <div className="theme-desc">{t.desc}</div>
                </span>
              </div>
            ))}
          </div>

          <label className="field">
            <span className="field-label">模型协议</span>
            <select value={protocol} disabled={saving || testing}
              onChange={e => changeProtocol(e.target.value as ModelProtocol)}>
              <option value="openai">OpenAI Chat Completions</option>
              <option value="anthropic">Anthropic Messages</option>
            </select>
          </label>

          <div className="field-label">厂商预设</div>
          <div className="chips preset-row">
            {presets.map((p) => (
              <span
                key={p.label}
                className={`chip ${activePreset?.label === p.label ? "on" : ""}`}
                onClick={() => applyPreset(p)}
              >
                {p.label}
              </span>
            ))}
            <span className={`chip ${!activePreset && baseUrl ? "on" : ""}`}>自定义</span>
          </div>

          <div className="field-label">知识库</div>
          <label className="switch-row">
            <input
              type="checkbox"
              checked={notesIn}
              onChange={(e) => setNotesIn(e.target.checked)}
            />
            <span>
              <b>笔记参与问答检索</b>
              <small>
                开启后，研究助手回答时会同时检索论文和你在论文详情页写的笔记，答案里标明来源是「我的笔记」；
                关闭后只检索论文。改动保存后生效。
              </small>
            </span>
          </label>

          <label className="field">
            <span className="field-label">Base URL</span>
            <input
              type="text"
              placeholder={protocol === "anthropic" ? "https://api.anthropic.com" : "https://api.openai.com/v1"}
              value={baseUrl}
              onChange={(e) => setBaseUrl(e.target.value)}
            />
          </label>

          <label className="field">
            <span className="field-label">API Key</span>
            <input
              type="password"
              placeholder={
                isSavedProtocol && view.has_key
                  ? `已配置（${view.api_key_masked}）——留空表示不修改`
                  : protocol === "anthropic" ? "输入 Anthropic API Key，或留空沿用该协议的密钥" : "输入 OpenAI 兼容端点的 API Key"
              }
              value={apiKey}
              onChange={(e) => setApiKey(e.target.value)}
              autoComplete="new-password"
            />
          </label>

          <label className="field">
            <span className="field-label">模型名</span>
            <input
              type="text"
              placeholder={protocol === "anthropic" ? "填写服务商提供的 Claude 模型 ID" : "GLM-4.7 / deepseek-chat / …"}
              value={model}
              onChange={(e) => setModel(e.target.value)}
            />
          </label>

          {testOut && (
            <div className={`test-out ${testOut.ok ? "ok" : "bad"}`}>
              {testOut.ok ? "✓ " : "✕ "}
              {testOut.message}
            </div>
          )}
          {err && <div className="err">⚠ {err}</div>}
          {savedNote && <div className="hint saved-note">· {savedNote}</div>}
        </div>

        <div className="modal-foot">
          {onLogout && (
            <button className="danger sm" onClick={onLogout}>
              退出登录
            </button>
          )}
          {onOpenChangePassword && (
            <button className="ghost sm" onClick={onOpenChangePassword}>
              修改密码
            </button>
          )}
          <button className="ghost" disabled={testing} onClick={doTest}>
            {testing ? "测试中…" : "测试连接"}
          </button>
          <span className="hint grow">测试会发一次极小的真实补全请求（约 8 token）。</span>
          <button className="primary" disabled={saving || !baseUrl.trim() || !model.trim()} onClick={doSave}>
            {saving ? "保存中…" : "保存"}
          </button>
        </div>
      </div>
    </div>
  );
}

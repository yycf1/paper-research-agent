import { useEffect, useState } from "react";
import { CheckCircle2, Loader2, Plus, X, XCircle } from "lucide-react";
import { v4Api } from "../api";
import type { FavoriteModel, SettingsData } from "../types";

export default function SettingsView({
  settings,
  theme,
  onSaved,
  onThemeChange,
  onShowToast,
}: {
  settings: SettingsData | null;
  theme: "light" | "dark";
  onSaved: (next: SettingsData) => void;
  onThemeChange: (next: "light" | "dark") => void;
  onShowToast: (msg: string) => void;
}) {
  const [baseUrl, setBaseUrl] = useState("");
  const [model, setModel] = useState("");
  const [apiKey, setApiKey] = useState("");
  const [protocol, setProtocol] = useState<"openai" | "anthropic">("openai");
  const [models, setModels] = useState<FavoriteModel[]>([]);
  const [newModelId, setNewModelId] = useState("");
  const [fetchedModels, setFetchedModels] = useState<string[]>([]);
  const [fetching, setFetching] = useState(false);

  const [embUrl, setEmbUrl] = useState("https://api.siliconflow.cn/v1");
  const [embModel, setEmbModel] = useState("BAAI/bge-m3");
  const [embKey, setEmbKey] = useState("");

  const [rrEnabled, setRrEnabled] = useState(true);
  const [rrModel, setRrModel] = useState("BAAI/bge-reranker-v2-m3");

  const [srcOpenAlex, setSrcOpenAlex] = useState(true);
  const [srcS2, setSrcS2] = useState(true);
  const [srcCrossref, setSrcCrossref] = useState(true);
  const [srcDblp, setSrcDblp] = useState(true);
  const [srcArxiv, setSrcArxiv] = useState(true);
  const [srcHf, setSrcHf] = useState(true);
  const [srcEpmc, setSrcEpmc] = useState(true);
  const [srcCore, setSrcCore] = useState(false);
  const [keyOpenAlex, setKeyOpenAlex] = useState("");
  const [keyS2, setKeyS2] = useState("");
  const [keyCore, setKeyCore] = useState("");
  const [proxy, setProxy] = useState("");

  const [saving, setSaving] = useState(false);
  const [testingChat, setTestingChat] = useState(false);
  const [chatTest, setChatTest] = useState<{ ok: boolean; msg: string } | null>(null);
  const [testingEmb, setTestingEmb] = useState(false);
  const [embTest, setEmbTest] = useState<{ ok: boolean; msg: string } | null>(null);

  useEffect(() => {
    if (!settings) return;
    const id = window.setTimeout(() => {
      setBaseUrl(settings.llm.base_url || "");
      setModel(settings.llm.model || "");
      setApiKey("");
      setProtocol(settings.llm.protocol || "openai");
      setModels(settings.llm.models || []);
      setEmbUrl(settings.embedding.base_url || "https://api.siliconflow.cn/v1");
      setEmbModel(settings.embedding.model || "BAAI/bge-m3");
      setEmbKey("");
      setRrEnabled(settings.reranker.enabled);
      setRrModel(settings.reranker.model || "BAAI/bge-reranker-v2-m3");
      setSrcOpenAlex(settings.sources.openalex ?? true);
      setSrcS2(settings.sources.semanticscholar ?? true);
      setSrcCrossref(settings.sources.crossref ?? true);
      setSrcDblp(settings.sources.dblp ?? true);
      setSrcArxiv(settings.sources.arxiv ?? true);
      setSrcHf(settings.sources.huggingface ?? true);
      setSrcEpmc(settings.sources.europepmc ?? true);
      setSrcCore(settings.sources.core ?? false);
      setKeyOpenAlex("");
      setKeyS2("");
      setKeyCore("");
      setProxy(settings.proxy || "");
    }, 0);
    return () => window.clearTimeout(id);
  }, [settings]);

  const addModel = (mid: string) => {
    const clean = mid.trim();
    if (!clean) return;
    setModels((prev) => (prev.some((m) => m.id === clean) ? prev : [...prev, { id: clean, label: clean, thinking: "auto" }]));
    if (!model) setModel(clean);
    setNewModelId("");
  };

  const handleFetchModels = async () => {
    setFetching(true);
    try {
      const res = await v4Api.fetchGatewayModels({ base_url: baseUrl, api_key: apiKey || undefined, protocol });
      if (res.ok) setFetchedModels(res.models.slice(0, 40));
      else onShowToast(res.message);
    } catch (err) {
      onShowToast(err instanceof Error ? err.message : "获取失败");
    } finally {
      setFetching(false);
    }
  };

  const handleTestChat = async () => {
    setTestingChat(true);
    setChatTest(null);
    try {
      const res = await v4Api.testChatEndpoint({
        base_url: baseUrl,
        api_key: apiKey || undefined,
        model,
        protocol,
      });
      setChatTest({ ok: res.ok, msg: res.message });
    } catch (err) {
      setChatTest({ ok: false, msg: err instanceof Error ? err.message : "连接失败" });
    } finally {
      setTestingChat(false);
    }
  };

  const handleTestEmb = async () => {
    setTestingEmb(true);
    setEmbTest(null);
    try {
      const res = await v4Api.testEmbeddingEndpoint({
        base_url: embUrl,
        api_key: embKey || undefined,
        model: embModel,
      });
      setEmbTest({ ok: res.ok, msg: res.message });
    } catch (err) {
      setEmbTest({ ok: false, msg: err instanceof Error ? err.message : "连接失败" });
    } finally {
      setTestingEmb(false);
    }
  };

  const handleSave = async () => {
    setSaving(true);
    try {
      const next = await v4Api.saveSettings({
        base_url: baseUrl,
        model,
        ...(apiKey.trim() ? { api_key: apiKey.trim() } : {}),
        protocol,
        llm_models: models,
        embedding: {
          base_url: embUrl,
          model: embModel,
          ...(embKey.trim() ? { api_key: embKey.trim() } : {}),
        },
        reranker: {
          enabled: rrEnabled,
          base_url: embUrl,
          model: rrModel,
        },
        sources: {
          openalex: srcOpenAlex,
          semanticscholar: srcS2,
          crossref: srcCrossref,
          dblp: srcDblp,
          arxiv: srcArxiv,
          huggingface: srcHf,
          europepmc: srcEpmc,
          core: srcCore,
        },
        source_keys: {
          ...(keyOpenAlex.trim() ? { openalex: keyOpenAlex.trim() } : {}),
          ...(keyS2.trim() ? { semanticscholar: keyS2.trim() } : {}),
          ...(keyCore.trim() ? { core: keyCore.trim() } : {}),
        },
        proxy,
        theme,
      });
      onSaved(next);
    } finally {
      setSaving(false);
    }
  };

  return (
    <div className="h-full overflow-y-auto px-6 py-10">
      <div className="max-w-xl mx-auto space-y-6 text-sm">
        <h1 className="text-lg font-semibold tracking-tight">设置</h1>

        {/* 对话模型 */}
        <section className="v4-surface rounded-2xl p-5 space-y-4">
          <div className="flex items-center justify-between">
            <h2 className="font-medium">对话模型</h2>
            <div className="flex items-center gap-2 text-xs">
              <button
                type="button"
                onClick={() => void handleFetchModels()}
                disabled={fetching}
                className="px-2.5 py-1 rounded-lg border cursor-pointer pd-row-hover"
                style={{ borderColor: "var(--border-subtle)", color: "var(--ink-secondary)" }}
              >
                {fetching ? "获取中…" : "获取模型列表"}
              </button>
              <button
                type="button"
                onClick={() => void handleTestChat()}
                disabled={testingChat}
                className="px-2.5 py-1 rounded-lg border cursor-pointer pd-row-hover"
                style={{ borderColor: "var(--border-subtle)" }}
              >
                {testingChat ? "测试中…" : "测试连接"}
              </button>
            </div>
          </div>

          <div className="space-y-3 text-xs">
            <label className="block">
              <span style={{ color: "var(--ink-secondary)" }}>接口地址</span>
              <input
                value={baseUrl}
                onChange={(e) => setBaseUrl(e.target.value)}
                placeholder="https://api.openai.com/v1"
                className="mt-1 w-full px-3 py-2 rounded-xl border bg-transparent outline-none"
                style={{ borderColor: "var(--border-strong)" }}
              />
            </label>

            <label className="block">
              <span style={{ color: "var(--ink-secondary)" }}>
                API Key
                {settings?.llm.has_key && (
                  <span className="ml-2 text-emerald-600 dark:text-emerald-400">
                    已填写（{settings.llm.api_key_masked}）
                  </span>
                )}
              </span>
              <input
                type="password"
                value={apiKey}
                onChange={(e) => setApiKey(e.target.value)}
                placeholder="留空则保持原有密钥"
                className="mt-1 w-full px-3 py-2 rounded-xl border bg-transparent outline-none"
                style={{ borderColor: "var(--border-strong)" }}
              />
            </label>

            <div className="grid grid-cols-3 gap-3">
              <label className="col-span-2 block">
                <span style={{ color: "var(--ink-secondary)" }}>模型名称</span>
                <input
                  value={model}
                  onChange={(e) => setModel(e.target.value)}
                  className="mt-1 w-full px-3 py-2 rounded-xl border bg-transparent outline-none"
                  style={{ borderColor: "var(--border-strong)" }}
                />
              </label>
              <label className="block">
                <span style={{ color: "var(--ink-secondary)" }}>协议</span>
                <select
                  value={protocol}
                  onChange={(e) => setProtocol(e.target.value as "openai" | "anthropic")}
                  className="mt-1 w-full px-2.5 py-2 rounded-xl border outline-none"
                  style={{ background: "var(--bg-surface)", borderColor: "var(--border-strong)" }}
                >
                  <option value="openai">OpenAI</option>
                  <option value="anthropic">Anthropic</option>
                </select>
              </label>
            </div>

            {chatTest && (
              <div
                className={`rounded-xl px-3 py-2 flex items-center gap-2 ${
                  chatTest.ok ? "bg-emerald-500/10 text-emerald-700 dark:text-emerald-300" : "bg-rose-500/10 text-rose-600 dark:text-rose-300"
                }`}
              >
                {chatTest.ok ? <CheckCircle2 className="w-3.5 h-3.5 shrink-0" /> : <XCircle className="w-3.5 h-3.5 shrink-0" />}
                <span>{chatTest.msg}</span>
              </div>
            )}

            {/* 常用模型列表 */}
            <div className="pt-1 space-y-2">
              <div style={{ color: "var(--ink-secondary)" }}>常用模型</div>
              <div className="flex flex-wrap gap-1.5">
                {models.map((m) => (
                  <span
                    key={m.id}
                    className="inline-flex items-center gap-1.5 px-2.5 py-1 rounded-lg border text-xs"
                    style={{
                      background: m.id === model ? "var(--bg-active)" : "var(--bg-subtle)",
                      borderColor: "var(--border-subtle)",
                    }}
                  >
                    <button type="button" onClick={() => setModel(m.id)} className="cursor-pointer">
                      {m.id}
                    </button>
                    <button
                      type="button"
                      onClick={() => setModels((prev) => prev.filter((x) => x.id !== m.id))}
                      className="opacity-50 hover:opacity-100 cursor-pointer"
                    >
                      <X className="w-3 h-3" />
                    </button>
                  </span>
                ))}
              </div>
              <div className="flex gap-1.5">
                <input
                  value={newModelId}
                  onChange={(e) => setNewModelId(e.target.value)}
                  onKeyDown={(e) => e.key === "Enter" && (e.preventDefault(), addModel(newModelId))}
                  placeholder="添加常用模型名…"
                  className="flex-1 px-3 py-1.5 rounded-xl border bg-transparent outline-none"
                  style={{ borderColor: "var(--border-subtle)" }}
                />
                <button
                  type="button"
                  onClick={() => addModel(newModelId)}
                  className="inline-flex items-center gap-1 px-3 py-1.5 rounded-xl border cursor-pointer pd-row-hover"
                  style={{ borderColor: "var(--border-subtle)" }}
                >
                  <Plus className="w-3.5 h-3.5" />
                  添加
                </button>
              </div>
              {fetchedModels.length > 0 && (
                <div className="flex flex-wrap gap-1.5 pt-1 max-h-24 overflow-y-auto">
                  {fetchedModels.map((fid) => (
                    <button
                      key={fid}
                      type="button"
                      onClick={() => addModel(fid)}
                      className="px-2 py-0.5 rounded-md border text-[11px] cursor-pointer pd-row-hover"
                      style={{ borderColor: "var(--border-subtle)", color: "var(--ink-secondary)" }}
                    >
                      + {fid}
                    </button>
                  ))}
                </div>
              )}
            </div>
          </div>
        </section>

        {/* 向量模型 */}
        <section className="v4-surface rounded-2xl p-5 space-y-4">
          <div className="flex items-center justify-between">
            <h2 className="font-medium">向量模型</h2>
            <button
              type="button"
              onClick={() => void handleTestEmb()}
              disabled={testingEmb}
              className="px-2.5 py-1 rounded-lg border text-xs cursor-pointer pd-row-hover"
              style={{ borderColor: "var(--border-subtle)" }}
            >
              {testingEmb ? "测试中…" : "测试连接"}
            </button>
          </div>

          <div className="space-y-3 text-xs">
            <label className="block">
              <span style={{ color: "var(--ink-secondary)" }}>接口地址</span>
              <input
                value={embUrl}
                onChange={(e) => setEmbUrl(e.target.value)}
                className="mt-1 w-full px-3 py-2 rounded-xl border bg-transparent outline-none"
                style={{ borderColor: "var(--border-strong)" }}
              />
            </label>
            <label className="block">
              <span style={{ color: "var(--ink-secondary)" }}>
                API Key
                {settings?.embedding.has_key && (
                  <span className="ml-2 text-emerald-600 dark:text-emerald-400">
                    已填写（{settings.embedding.api_key_masked}）
                  </span>
                )}
              </span>
              <input
                type="password"
                value={embKey}
                onChange={(e) => setEmbKey(e.target.value)}
                placeholder="独立填写向量模型密钥，留空保持不变"
                className="mt-1 w-full px-3 py-2 rounded-xl border bg-transparent outline-none"
                style={{ borderColor: "var(--border-strong)" }}
              />
            </label>
            <label className="block">
              <span style={{ color: "var(--ink-secondary)" }}>模型名称</span>
              <input
                value={embModel}
                onChange={(e) => setEmbModel(e.target.value)}
                className="mt-1 w-full px-3 py-2 rounded-xl border bg-transparent outline-none"
                style={{ borderColor: "var(--border-strong)" }}
              />
            </label>

            {embTest && (
              <div
                className={`rounded-xl px-3 py-2 flex items-center gap-2 ${
                  embTest.ok ? "bg-emerald-500/10 text-emerald-700 dark:text-emerald-300" : "bg-rose-500/10 text-rose-600 dark:text-rose-300"
                }`}
              >
                {embTest.ok ? <CheckCircle2 className="w-3.5 h-3.5 shrink-0" /> : <XCircle className="w-3.5 h-3.5 shrink-0" />}
                <span>{embTest.msg}</span>
              </div>
            )}

            <div className="pt-2 border-t flex items-center justify-between gap-4" style={{ borderColor: "var(--border-subtle)" }}>
              <label className="inline-flex items-center gap-2 cursor-pointer">
                <input
                  type="checkbox"
                  checked={rrEnabled}
                  onChange={(e) => setRrEnabled(e.target.checked)}
                  className="accent-zinc-800 dark:accent-zinc-200"
                />
                <span>启用检索重排序</span>
              </label>
              {rrEnabled && (
                <input
                  value={rrModel}
                  onChange={(e) => setRrModel(e.target.value)}
                  className="w-56 px-2.5 py-1 rounded-lg border bg-transparent outline-none"
                  style={{ borderColor: "var(--border-subtle)" }}
                />
              )}
            </div>
          </div>
        </section>

        {/* 检索来源与外观 */}
        <section className="v4-surface rounded-2xl p-5 space-y-4 text-xs">
          <div className="flex items-center justify-between">
            <span className="font-medium text-sm">外观</span>
            <div className="pd-seg-wrap">
              <button
                type="button"
                onClick={() => onThemeChange("light")}
                className={`pd-seg-btn ${theme === "light" ? "is-active" : ""}`}
              >
                浅色
              </button>
              <button
                type="button"
                onClick={() => onThemeChange("dark")}
                className={`pd-seg-btn ${theme === "dark" ? "is-active" : ""}`}
              >
                深色
              </button>
            </div>
          </div>

          <div className="pt-3 border-t space-y-3" style={{ borderColor: "var(--border-subtle)" }}>
            <div style={{ color: "var(--ink-secondary)" }}>默认检索数据源</div>
            <div className="grid grid-cols-2 sm:grid-cols-4 gap-2.5">
              {[
                { label: "OpenAlex", val: srcOpenAlex, set: setSrcOpenAlex, title: "开放学术图谱（含中文期刊与近年被引）" },
                { label: "Semantic Scholar", val: srcS2, set: setSrcS2, title: "全学科检索，含高影响力引用与 OA PDF" },
                { label: "Crossref", val: srcCrossref, set: setSrcCrossref, title: "DOI 期刊与会议题录（含中文期刊）" },
                { label: "DBLP", val: srcDblp, set: setSrcDblp, title: "计算机领域会议与期刊题录" },
                { label: "arXiv", val: srcArxiv, set: setSrcArxiv, title: "预印本库（提供 PDF）" },
                { label: "HF Papers", val: srcHf, set: setSrcHf, title: "AI 领域近期论文（含社区点赞）" },
                { label: "Europe PMC", val: srcEpmc, set: setSrcEpmc, title: "生物医学与生命科学文献库" },
                { label: "CORE", val: srcCore, set: setSrcCore, title: "开放获取 PDF 文献库（建议配置 API Key）" },
              ].map((s) => (
                <label
                  key={s.label}
                  title={s.title}
                  className="inline-flex items-center gap-1.5 cursor-pointer"
                >
                  <input
                    type="checkbox"
                    checked={s.val}
                    onChange={(e) => s.set(e.target.checked)}
                    className="accent-zinc-800 dark:accent-zinc-200"
                  />
                  <span>{s.label}</span>
                </label>
              ))}
            </div>

            <div className="pt-2 border-t space-y-2.5" style={{ borderColor: "var(--border-subtle)" }}>
              <div style={{ color: "var(--ink-secondary)" }}>
                数据源 API Key（可选，填写可提升请求配额）
              </div>
              <div className="grid grid-cols-1 sm:grid-cols-3 gap-2.5">
                <label className="block">
                  <span style={{ color: "var(--ink-muted)" }}>
                    Semantic Scholar
                    {settings?.source_keys?.semanticscholar?.has_key && (
                      <span className="ml-1.5 text-emerald-600 dark:text-emerald-400">
                        已配 ({settings.source_keys.semanticscholar.api_key_masked})
                      </span>
                    )}
                  </span>
                  <input
                    type="password"
                    value={keyS2}
                    onChange={(e) => setKeyS2(e.target.value)}
                    placeholder="选填 S2 API Key"
                    className="mt-1 w-full px-2.5 py-1.5 rounded-xl border bg-transparent outline-none"
                    style={{ borderColor: "var(--border-strong)" }}
                  />
                </label>
                <label className="block">
                  <span style={{ color: "var(--ink-muted)" }}>
                    OpenAlex
                    {settings?.source_keys?.openalex?.has_key && (
                      <span className="ml-1.5 text-emerald-600 dark:text-emerald-400">
                        已配 ({settings.source_keys.openalex.api_key_masked})
                      </span>
                    )}
                  </span>
                  <input
                    type="password"
                    value={keyOpenAlex}
                    onChange={(e) => setKeyOpenAlex(e.target.value)}
                    placeholder="选填 OpenAlex Key"
                    className="mt-1 w-full px-2.5 py-1.5 rounded-xl border bg-transparent outline-none"
                    style={{ borderColor: "var(--border-strong)" }}
                  />
                </label>
                <label className="block">
                  <span style={{ color: "var(--ink-muted)" }}>
                    CORE
                    {settings?.source_keys?.core?.has_key && (
                      <span className="ml-1.5 text-emerald-600 dark:text-emerald-400">
                        已配 ({settings.source_keys.core.api_key_masked})
                      </span>
                    )}
                  </span>
                  <input
                    type="password"
                    value={keyCore}
                    onChange={(e) => setKeyCore(e.target.value)}
                    placeholder="选填 CORE Key"
                    className="mt-1 w-full px-2.5 py-1.5 rounded-xl border bg-transparent outline-none"
                    style={{ borderColor: "var(--border-strong)" }}
                  />
                </label>
              </div>
            </div>

            <label className="block pt-1">
              <span style={{ color: "var(--ink-secondary)" }}>网络代理（可选）</span>
              <input
                value={proxy}
                onChange={(e) => setProxy(e.target.value)}
                placeholder="例如 http://127.0.0.1:7890"
                className="mt-1 w-full px-3 py-2 rounded-xl border bg-transparent outline-none"
                style={{ borderColor: "var(--border-strong)" }}
              />
            </label>
          </div>
        </section>

        <div className="flex justify-end pb-6">
          <button
            type="button"
            disabled={saving}
            onClick={() => void handleSave()}
            className="pd-btn-primary inline-flex items-center gap-1.5 px-5 py-2 rounded-xl text-xs font-medium"
          >
            {saving && <Loader2 className="w-3.5 h-3.5 animate-spin" />}
            保存设置
          </button>
        </div>
      </div>
    </div>
  );
}

import { useState } from "react";
import { SOURCE_LABELS } from "../../labels";

/** 发现页空态里的一键示例方向：点一下就带着这个主题发起检索。 */
const DISCOVER_SAMPLES = [
  "图神经网络 推荐系统",
  "retrieval augmented generation",
  "agent tool use",
  "知识图谱 问答",
];

type FieldScope = "all" | "title" | "abstract";
type SortKey = "relevance" | "citations" | "newest";

/** 高级检索默认时间窗（近五年）的基准年份。 */
const THIS_YEAR = new Date().getFullYear();

const FIELD_LABELS: Record<FieldScope, string> = {
  all: "全部字段",
  title: "仅标题",
  abstract: "仅摘要",
};
const SORT_LABELS: Record<SortKey, string> = {
  relevance: "相关度",
  citations: "引用数",
  newest: "最新发表",
};

export interface SearchFilters {
  sources: string[];
  year_from: number | null;
  year_to: number | null;
  field: FieldScope;
  author: string;
  sort: SortKey;
  min_citations: number | null;
  oa_only: boolean;
  /** 每个子查询在每个源上取几篇（接口上限 50）。 */
  max_results: number;
}

/** 条数档位：100 条以上一屏翻不完，反而更难挑，所以给到 50 封顶。 */
const RESULT_COUNTS = [10, 20, 30, 50];

/**
 * 发现页检索表单：主搜索框、来源勾选、高级筛选与示例方向。
 * 筛选条件状态内聚在组件里，发起检索时打包交给页面执行。
 */
export default function SearchPanel({
  searching,
  showSamples = true,
  onSearch,
}: {
  searching: boolean;
  /** 有检索结果后收起示例方向，聚焦在结果上。 */
  showSamples?: boolean;
  onSearch: (query: string, filters: SearchFilters) => void;
}) {
  const [searchQuery, setSearchQuery] = useState("");
  const [sources, setSources] = useState<string[]>(["openalex", "europepmc"]);
  // 高级检索（M13）：折叠面板，默认收起保持简单
  const [showAdvanced, setShowAdvanced] = useState(false);
  // 默认只看近五年：学术检索里 1989 年的老文章对找资料几乎无用，
  // 想找经典文献可以点「不限」或自己改年份。
  const [yearFrom, setYearFrom] = useState(String(THIS_YEAR - 4));
  const [yearTo, setYearTo] = useState("");
  const [author, setAuthor] = useState("");
  const [field, setField] = useState<FieldScope>("all");
  const [sortKey, setSortKey] = useState<SortKey>("relevance");
  const [minCitations, setMinCitations] = useState("");
  const [oaOnly, setOaOnly] = useState(false);
  // 条数默认 10，与后端 /search 的默认值一致：不改这里就等于没动行为
  const [maxResults, setMaxResults] = useState(10);

  const toggleSource = (s: string) =>
    setSources((cur) =>
      cur.includes(s) ? cur.filter((x) => x !== s) : [...cur, s],
    );

  const filters = (): SearchFilters => ({
    sources,
    year_from: yearFrom ? Number(yearFrom) : null,
    year_to: yearTo ? Number(yearTo) : null,
    field,
    author: author.trim(),
    sort: sortKey,
    min_citations: minCitations ? Number(minCitations) : null,
    oa_only: oaOnly,
    max_results: maxResults,
  });

  const canSearch = !searching && !!searchQuery.trim() && sources.length > 0;

  return (
    <div className="lib-head">
      <div className="lib-row main">
        <input
          type="text"
          className="lib-search"
          placeholder="输入主题检索论文，如「图神经网络 推荐系统」…"
          value={searchQuery}
          onChange={(e) => setSearchQuery(e.target.value)}
          onKeyDown={(e) => e.key === "Enter" && canSearch && onSearch(searchQuery.trim(), filters())}
        />
        <button
          className="primary"
          disabled={!canSearch}
          onClick={() => onSearch(searchQuery.trim(), filters())}
        >
          {searching ? "检索中…" : "检索"}
        </button>
      </div>
      <div className="lib-row sub">
        <span className="hint row-label">来源</span>
        <div className="chips">
          {Object.entries(SOURCE_LABELS).map(([key, label]) => (
            <span
              key={key}
              className={`chip ${sources.includes(key) ? "on" : ""}`}
              onClick={() => toggleSource(key)}
            >
              {label}
            </span>
          ))}
        </div>
        <span className="flex-spacer" />
        <label className="per-source" title="每个子查询在每个来源上取几篇；条数越多检索越慢">
          每源
          <select
            value={maxResults}
            onChange={(e) => setMaxResults(Number(e.target.value))}
          >
            {RESULT_COUNTS.map((n) => (
              <option key={n} value={n}>
                {n} 篇
              </option>
            ))}
          </select>
        </label>
        <button
          className="ghost sm"
          onClick={() => setShowAdvanced((v) => !v)}
          title="作者、标题/摘要限定、排序、引用数与全文过滤"
        >
          高级筛选 {showAdvanced ? "▲" : "▼"}
        </button>
      </div>
      <p className="hint discovery-dl-note">
        <b>关于全文下载：</b>EuropePMC、MDPI、ScienceDirect、ACM 等来源有反爬或付费墙，
        自动下载可能失败，这类论文不会留在库里；重要论文用右上角「导入文献」上传 PDF/DOCX 即可，
        后续解析与问答流程相同。
      </p>
      {showAdvanced && (
        <div className="adv-grid">
          <label className="adv-field">
            <span>作者</span>
            <input
              type="text"
              placeholder="如 Yann LeCun"
              value={author}
              onChange={(e) => setAuthor(e.target.value)}
            />
          </label>
          <label className="adv-field">
            <span>匹配字段</span>
            <select
              value={field}
              onChange={(e) => setField(e.target.value as FieldScope)}
            >
              {(Object.keys(FIELD_LABELS) as FieldScope[]).map((k) => (
                <option key={k} value={k}>
                  {FIELD_LABELS[k]}
                </option>
              ))}
            </select>
          </label>
          <label className="adv-field">
            <span>排序</span>
            <select
              value={sortKey}
              onChange={(e) => setSortKey(e.target.value as SortKey)}
            >
              {(Object.keys(SORT_LABELS) as SortKey[]).map((k) => (
                <option key={k} value={k}>
                  {SORT_LABELS[k]}
                </option>
              ))}
            </select>
          </label>
          <label className="adv-field">
            <span>最低被引</span>
            <input
              type="number"
              placeholder="不限"
              min={0}
              value={minCitations}
              onChange={(e) => setMinCitations(e.target.value)}
            />
          </label>
          <div className="adv-field adv-year-field">
            <span>发表年份</span>
            <div className="adv-year">
              <input
                type="number"
                placeholder="不限"
                min={1900}
                max={2100}
                value={yearFrom}
                onChange={(e) => setYearFrom(e.target.value)}
              />
              <i>–</i>
              <input
                type="number"
                placeholder="至今"
                min={1900}
                max={2100}
                value={yearTo}
                onChange={(e) => setYearTo(e.target.value)}
              />
            </div>
            <div className="adv-quick">
              <button
                type="button"
                className={yearFrom === String(THIS_YEAR - 4) && !yearTo ? "on" : ""}
                onClick={() => {
                  setYearFrom(String(THIS_YEAR - 4));
                  setYearTo("");
                }}
              >
                近5年
              </button>
              <button
                type="button"
                className={yearFrom === String(THIS_YEAR - 9) && !yearTo ? "on" : ""}
                onClick={() => {
                  setYearFrom(String(THIS_YEAR - 9));
                  setYearTo("");
                }}
              >
                近10年
              </button>
              <button
                type="button"
                className={!yearFrom && !yearTo ? "on" : ""}
                onClick={() => {
                  setYearFrom("");
                  setYearTo("");
                }}
              >
                不限
              </button>
            </div>
          </div>
          <label className="adv-check">
            <input
              type="checkbox"
              checked={oaOnly}
              onChange={(e) => setOaOnly(e.target.checked)}
            />
            仅看有全文链接的
          </label>
        </div>
      )}
      {!showAdvanced && sources.length === 0 && (
        <p className="hint">至少选择一个数据源后才能检索。</p>
      )}
      {showSamples && (
        <div className="discover-samples">
          <span className="hint">先试一个方向：</span>
          <div className="chips">
            {DISCOVER_SAMPLES.map((topic) => (
              <button
                key={topic}
                className="chip"
                disabled={searching || sources.length === 0}
                onClick={() => {
                  setSearchQuery(topic);
                  onSearch(topic, filters());
                }}
              >
                {topic}
              </button>
            ))}
          </div>
        </div>
      )}
    </div>
  );
}

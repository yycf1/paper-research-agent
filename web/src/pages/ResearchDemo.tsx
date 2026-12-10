import { useState } from "react";
import type { ComparisonReply, FieldFact, SourceRef } from "../api";
import CitedAnswer from "../components/CitedAnswer";
import ComparisonResult from "../components/ComparisonResult";
import Icon from "../components/Icon";

const papers = [
  { id: "fixed-split", title: "固定测试集的文献检索", dataset: "LibraryQA-A", split: "固定测试集", value: 0.62,
    protocol: "在全量候选文献中检索",
    excerpt: "We evaluate on LibraryQA-A using a fixed held-out test split. Recall@10 is 0.62 across the full candidate collection." },
  { id: "cross-validation", title: "交叉验证的文献检索", dataset: "LibraryQA-B", split: "五折交叉验证", value: 0.68,
    protocol: null,
    excerpt: "We evaluate on LibraryQA-B using five-fold cross-validation. Mean Recall@10 across folds is 0.68." },
] as const;

function demoFile(id: string, page?: number) {
  return `${import.meta.env.BASE_URL}research-demo/${id}.pdf${page ? `#page=${page}` : ""}`;
}

async function resolveDemoFile(id: string, page?: number) {
  return { url: demoFile(id, page), label: page ? `打开 PDF 第 ${page} 页` : "打开原 PDF" };
}

const sources: SourceRef[] = papers.map((p, i) => ({
  n: [i + 1], paper_id: p.id, title: p.title, section: "Evaluation", page: 2,
  chunks: [{ n: i + 1, chunk_id: `${p.id}:evaluation`, page: 2, text: p.excerpt }],
}));

const comparison: ComparisonReply = {
  papers: papers.map(p => {
    function fact(field: FieldFact["field"], value: FieldFact["normalized_value"]): FieldFact {
      return { field, raw_value: value, normalized_value: value, citation_status: "valid",
        support_status: "unverified", claim_sha256: `${p.id}:${field}`, issues: [], review: null,
        evidence: [{ paper_id: p.id, chunk_id: `${p.id}:evaluation`, section: "Evaluation", page: 2, quote: p.excerpt }] };
    }
    return { paper_id: p.id, title: p.title, field_evidence: {
      paper_id: p.id, source_version: "research-demo-v1",
      fields: {
        research_goal: [],
        datasets: [fact("datasets", { name: p.dataset, split: p.split })],
        metrics: [fact("metrics", { name: "Recall@10", value: p.value, unit: "比例", split: p.split,
          dataset: p.dataset, evaluation_protocol: p.protocol })],
      },
      omitted: {}, unmatched_reviews: 0, load_issues: [], numeric_comparison: { ranking_allowed: false, reason: "实验口径不同" },
    } };
  }),
  comparability: { pairs: [{ paper_ids: papers.map(p => p.id), metrics: [{
    left_metric: "Recall@10", right_metric: "Recall@10",
    different_conditions: ["评估数据集不同", "测试划分为固定测试集和五折交叉验证"],
    missing_conditions: ["《交叉验证的文献检索》未记录候选集合与评估协议"],
  }] }] },
};

const cases = [
  { id: "ask", label: "带原文的回答", question: "两份资料分别使用什么数据集和测试划分？" },
  { id: "compare", label: "实验条件比较", question: "两份资料的 Recall@10 可以直接比较吗？" },
  { id: "insufficient", label: "证据不足", question: "两种方法在同一台机器上的平均推理耗时是多少？" },
] as const;

export default function ResearchDemo() {
  const [selected, setSelected] = useState<string[]>(papers.map(p => p.id));
  const [active, setActive] = useState<(typeof cases)[number]>(cases[0]);
  const ready = selected.length === papers.length;
  return <main className="research-demo">
    <header className="demo-nav">
      <a href="./" className="demo-brand"><span className="brand-mark"><Icon name="library" size={20} /></span>Paper Research</a>
      <a href="./" className="btn-outline">打开工作区 ↗</a>
    </header>
    <div className="demo-layout">
      <header className="demo-intro">
        <h1>论文问答与原文核对</h1>
        <p>选择两份资料，核对一条回答，再检查同名指标的实验条件。</p>
      </header>
      <aside className="demo-library" aria-label="示例资料">
        <h2>资料范围 <small>{selected.length} / {papers.length}</small></h2>
        {papers.map(p => <label className="demo-paper" key={p.id}>
          <input type="checkbox" checked={selected.includes(p.id)} onChange={() => setSelected(ids =>
            ids.includes(p.id) ? ids.filter(id => id !== p.id) : [...ids, p.id])} />
          <span><strong>{p.title}</strong><small>{p.dataset} · {p.split}</small></span>
        </label>)}
        <p>这两份原创合成资料和固定回答用于体验交互。</p>
      </aside>
      <section className="demo-result" aria-label="示例结果">
        <div className="demo-cases" role="group" aria-label="示例操作">
          {cases.map(item => <button key={item.id} type="button" aria-pressed={item === active}
            onClick={() => setActive(item)}>{item.label}</button>)}
        </div>
        {!ready ? <p className="demo-empty" role="status">请勾选两份资料，查看固定回答与依据。</p> :
          <div className="demo-result-body">
            <div className="demo-question"><span className="hint">研究问题</span><h2>{active.question}</h2></div>
            {active.id === "ask" && <CitedAnswer
              text="**LibraryQA-A** 使用固定的独立测试集 [1]。**LibraryQA-B** 使用五折交叉验证 [2]。"
              sources={sources} resolveFile={resolveDemoFile} />}
            {active.id === "compare" && <ComparisonResult result={comparison} demoFile={demoFile} />}
            {active.id === "insufficient" && <div className="demo-insufficient" role="status">
              <strong>当前资料无法确定推理耗时</strong>
              <p>两份材料的实验段落报告了 Recall@10，缺少执行硬件与耗时记录。可补充论文附录或原始运行日志后再核对。</p>
            </div>}
          </div>}
      </section>
    </div>
  </main>;
}

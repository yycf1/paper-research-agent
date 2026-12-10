import { useEffect, useRef, useState } from "react";
import { api, type ComparisonReply } from "../api";
import FieldEvidence from "./FieldEvidence";

export default function ComparisonResult({ result, demoFile, snapshot = false }: {
  result: ComparisonReply;
  demoFile?: (id: string, page?: number) => string;
  snapshot?: boolean;
}) {
  const [fileTypes, setFileTypes] = useState<Record<string, string | null | undefined>>({});
  const [pairIndex, setPairIndex] = useState(0);
  const metricsRow = useRef<HTMLDivElement>(null);
  const pairs = result.comparability?.pairs ?? [];
  const activeIndex = pairIndex < pairs.length ? pairIndex : 0;
  const pair = pairs[activeIndex];
  const visiblePapers = pair && result.papers.length > 2
    ? result.papers.filter(p => pair.paper_ids.includes(p.paper_id))
    : result.papers;
  const paperLabel = (id: string) => result.papers.find(p => p.paper_id === id)?.title ?? "论文记录不可用";
  const demoTypes = demoFile ? Object.fromEntries(result.papers.map(p => [p.paper_id, "pdf"])) : undefined;

  useEffect(() => {
    if (demoFile || snapshot) return;
    let current = true;
    void Promise.allSettled(result.papers.map(p => api.paper(p.paper_id))).then(results => {
      if (!current) return;
      const papers = results.flatMap(r => r.status === "fulfilled" && r.value.has_local_file ? [r.value] : []);
      setFileTypes(Object.fromEntries(papers.map(p => [p.source_id, p.local_file_type])));
    });
    return () => { current = false; };
  }, [result, demoFile, snapshot]);

  const openMetricEvidence = () => {
    const row = metricsRow.current?.querySelector<HTMLTableRowElement>("tbody tr:last-child");
    row?.querySelector<HTMLElement>("summary")?.focus({ preventScroll: true });
    row?.scrollIntoView({ block: "nearest" });
  };

  return <section className="conversation-comparison">
    <h2>论文比较与原文依据</h2>
    {pairs.length > 1 && <label className="comparison-pair-picker">比较论文对
      <select value={activeIndex} onChange={event => setPairIndex(Number(event.target.value))}>
        {pairs.map((p, i) => <option key={i} value={i}>{p.paper_ids.map(paperLabel).join(" / ")}</option>)}
      </select>
    </label>}
    {pair && <div className="comparison-conditions">
      <div className="comparison-heading"><div>
        <h3>实验条件核对</h3>
        <p>{pair.paper_ids.map(paperLabel).join(" 与 ")}</p>
      </div>
      {pair.metrics.length > 0 && visiblePapers.length > 0 && <button className="ghost" onClick={openMetricEvidence}>查看指标依据 ↓</button>}</div>
      {!pair.metrics.length && <p className="hint">尚未提取指标，无法核对条件。</p>}
      {pair.metrics.map((metric, n) => <div className="comparison-metric" key={n}>
        <strong>{metric.left_metric ?? "未知指标"} / {metric.right_metric ?? "未知指标"}</strong>
        <div className="comparison-findings">
          {metric.different_conditions.length > 0 && <div className="comparison-finding difference">
            <b>条件不同</b><p>{metric.different_conditions.join("、")}</p>
          </div>}
          {metric.missing_conditions.length > 0 && <div className="comparison-finding missing">
            <b>条件缺失</b><p>{metric.missing_conditions.join("、")}</p>
          </div>}
          {!metric.different_conditions.length && !metric.missing_conditions.length &&
            <p className="hint">已记录条件相同，仍需人工核对可比性。</p>}
        </div>
      </div>)}
    </div>}
    {!demoFile && visiblePapers.length > 0 && <div className="comparison-review-links" aria-label="打开字段复核">
      {visiblePapers.map(paper => <a key={paper.paper_id}
        href={`?tab=library&paper=${encodeURIComponent(paper.paper_id)}&section=facts`}
        target="_blank" rel="noreferrer">{paper.title} · 复核字段 ↗</a>)}
    </div>}
    <div ref={metricsRow}><FieldEvidence papers={visiblePapers} fileTypes={demoTypes ?? fileTypes} originalFile={demoFile} /></div>
    {!result.papers.length && <p>{result.note ?? "暂无可用比较证据，请先处理所选论文。"}</p>}
  </section>;
}

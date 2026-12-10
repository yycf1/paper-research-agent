# 证据级评测与逐阶段诊断

本文档说明系统的证据级诊断机制，用于定位检索问答链中“证据究竟在哪个阶段丢失”——区分**召回遗漏**、**融合/重排掉出 Top-k**、**引用结构异常**与**答案语义偏差**。

## 核心命令

- `pa evidence-snapshot`：导出当前索引文本及版本摘要（SHA256），不调用外部模型。快照默认保存在 `.gitignore` 忽略的 `data/` 目录下；覆盖已有文件需显式传 `--overwrite`。
- `pa eval-evidence`：逐题记录向量召回、BM25 召回、RRF 融合、重排、最终 Top-k 候选及降级信息。默认离线运行 BM25，输出 JSON 与 Markdown 报告。
- `pa review-evidence`：向已保存的评测报告附加人工核对结论，不重新检索或调用模型。复核记录与答案、上下文、查询、标签及语料版本哈希绑定，内容变更后自动失效。
- **可选 QA Trace**：问答链支持按需采集原问题、实际检索查询、多轮改写状态、最终上下文片段与模型调用用量，常规问答零额外开销。

```mermaid
flowchart LR
    Q[问题或改写查询] --> V[向量候选]
    Q --> B[BM25 候选]
    V --> F[RRF 融合]
    B --> F
    F --> R[重排或降级]
    R --> K[最终 Top-k]
    K --> A[证据门控与答案生成]
    A --> C[引用结构校验与人工语义复核]
```

## 设计动机

传统的章节名子串评测无法区分“命中了正确章节但漏掉具体事实”与“正确证据在候选阶段已召回但被 Top-k 截断”。证据级评测将标签细化到 `paper_id`、`chunk_id`、文本摘要与摘录，支持同一证据组的多个等价备选片段以及跨论文多组证据要求。

- 语料版本变化或标注片段失效时自动排除评分，避免把标签漂移误判为检索退步。
- 引用编号 `[n]` 校验仅验证结构合法性，与语义是否真正支持结论分开度量。

## 离线基线与复跑

在 1,093 个文本块上构建了 11 条开发诊断题（10 条标注解析文本证据，1 条待标注），覆盖单篇事实、全库查询、多轮指代与跨论文查询。运行离线 BM25（`k=8`）的基线摘要见 [BM25 离线诊断报告](evidence_bm25_baseline.md)，题目与证据标签见 [eval/evidence_cases.json](../eval/evidence_cases.json)。

### 使用内置合成样例体验（免密钥）

```bash
uv run pa eval-evidence \
  --dataset examples/offline-evidence/cases.json \
  --snapshot examples/offline-evidence/corpus.json \
  --mode bm25 --k 2 \
  --output data/evidence-eval/offline-demo.json
```

### 在本地文献库快照上复跑

```bash
# 1. 导出文本快照
uv run pa evidence-snapshot --output data/evidence-eval/corpus.json

# 2. 运行离线 BM25 诊断
uv run pa eval-evidence \
  --snapshot data/evidence-eval/corpus.json \
  --output data/evidence-eval/bm25-report.json
```

## 在线评测与人工复核

启用向量、混合或混合重排模式时，分别传入 `--mode vector`、`--mode hybrid` 或 `--mode hybrid-rerank` 并显式开启 `--live`；需要同时生成答案时追加 `--with-answers`。

人工复核文件顶层为 `reviews` 数组，每项包含 `case_id`、`artifact_sha256`、`reviewer` 及至少一个已核对的布尔字段（`answer_correct`、`citation_supported`、`refusal_correct`；未核对维度留 `null`）：

```bash
uv run pa review-evidence \
  --report data/evidence-eval/live.json \
  --reviews data/evidence-eval/reviews.json \
  --output data/evidence-eval/reviewed.json
```

## 相关代码入口

- 检索与问答链 trace：[src/paper_agent/rag/qa.py](../src/paper_agent/rag/qa.py)
- 诊断引擎与版本绑定：[src/paper_agent/rag/diagnostics.py](../src/paper_agent/rag/diagnostics.py)
- CLI 入口：[src/paper_agent/cli/diagnostics.py](../src/paper_agent/cli/diagnostics.py)
- 回归测试：[tests/test_evidence_diagnostics.py](../tests/test_evidence_diagnostics.py)

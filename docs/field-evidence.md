# 字段级证据绑定与版本校验

本文档说明研究目标、数据集与评价指标三个核心字段的证据绑定机制，用于支撑论文详情页的“字段依据”展示及跨论文比较中的实验口径核对。

## 设计背景

如果结构化抽取结果（`experiment.json`）与检索片段相互独立，即使回答里引用编号合法，也可能出现“抽取值来自表 A、引用片段却是表 B 或另一基线模型”的错配问题。

字段证据绑定将**字段原始值、规范化值、论文 ID、索引版本、片段 ID、页码与精确字符区间**封装在同一 `BoundFact` 模型中，并将**引用定位有效性（`citation_status`）**与**语义支持性（`support_status`）**严格解耦：

| 检查维度 | 当前实现 | 语义边界 |
| --- | --- | --- |
| 字段规范化 | 保留 `raw_value` 并生成 `normalized_value`，格式非法记为 `unknown` | 反映抽取结构是否可用，不代表论文未报告 |
| 引用定位 | 校验 `paper_id`、`chunk_id`、`source_version`、`text_sha256`、章节、页码与 `[start, end]` 逐字摘录 | 证明原文片段存在且定位准确 |
| 候选绑定 | 在本文全部已索引块内通过 BM25 查找候选，对数据集名与数值做边界匹配 | 输出待核对候选，默认保持 `unverified` |
| 语义支持 | 仅沿用 `claim_sha256` 完全匹配的显式人工复核记录 | 原文、抽取或引用集任一变化即停用旧复核 |
| 跨论文比较 | 条件差异或缺失时设置 `ranking_allowed=false`，并在界面与提示词中提示 | 禁止在实验口径未对齐时按裸值直接排名 |

## 版本一致性与人工复核

- **证据版本（`source_version`）**：基于该论文全部已索引块的 ID、文本摘要、章节与页码计算确定性指纹；索引读取顺序变化不影响候选排序。
- **事实摘要（`claim_sha256`）**：覆盖原始值、规范化值与当前有效引用集。原文重解析、抽取更新或引用集变化都会使旧复核自动归入 `unmatched_reviews`，避免陈旧结论误用。
- **本地复核记录**：可在 `data/knowledge/<safe_paper_dir>/fact_reviews.json` 写入人工复核结果，或在 Web 端字段依据面板保存：

```json
{
  "reviews": [
    {
      "claim_sha256": "<当前事实的完整摘要>",
      "reviewer": "<复核人>",
      "review_kind": "human",
      "status": "supported",
      "note": "核对结论与适用范围说明"
    }
  ]
}
```

合法状态包括 `supported`、`unsupported`、`conflict`、`not_applicable`，其中 `supported` 额外要求具备有效引用及合法字段值。

## 查看接口与离线检查

- Web 端：打开论文详情的“字段依据”页签，或在文献库勾选多篇论文发起比较。
- 只读 API：`GET /api/papers/{paper_id}/facts`
- 离线检查脚本（仅读取本地已有抽取与索引，不调用外部模型）：

```bash
uv run python scripts/inspect_field_evidence.py \
  --paper-id <paper_id_1> \
  --paper-id <paper_id_2> \
  --output data/evidence-eval/field-evidence.json
```

示例快照见 [字段证据快照](field_evidence_validation.md) 与 [完整快照 JSON](field_evidence_validation.json)。

## 相关代码入口

- 核心模型与校验逻辑：[src/paper_agent/extraction/evidence.py](../src/paper_agent/extraction/evidence.py)
- 事实加载与复核读取：[src/paper_agent/services/facts.py](../src/paper_agent/services/facts.py)
- Agent 比较工具透传：[src/paper_agent/agent/executor.py](../src/paper_agent/agent/executor.py)、[src/paper_agent/agent/loop.py](../src/paper_agent/agent/loop.py)
- 前端渲染组件：[web/src/components/FieldEvidence.tsx](../web/src/components/FieldEvidence.tsx)、[web/src/components/ComparisonResult.tsx](../web/src/components/ComparisonResult.tsx)
- 回归测试：[tests/test_field_evidence.py](../tests/test_field_evidence.py)

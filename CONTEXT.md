# CONTEXT — 领域词汇表

架构讨论与文档写作的统一词汇（新概念定名时更新此表）；行为细节以 docs/architecture.md 为准。

## 生命周期

- **论文生命周期** — 一篇论文从发现到可问答的状态序列：discovered → downloaded → parsed → analyzed → indexed。每步失败保留原状态并写 error，重跑从断点继续。
- **阶段（stage）** — 生命周期上的单篇操作：下载、解析、知识提取（experiment + report）、向量索引。**单篇规则**统一在 services/lifecycle.py（StageResult 为统一结果）；**批处理策略**——选谁、怎么报告、错误粒度、预算/进度——留在各入口（CLI 命令、LangGraph 批处理、Web 单篇驱动）。
- **断点续跑** — 不依赖重型 checkpoint：每阶段围绕 library.db 状态决定跳过或执行，中断后重跑即续。
- **download_failed 重试** — 下载失败也重走下载（断点续跑的一部分）；no_link（无 OA 全文候选）保持 discovered，不算失败状态。

## 产物与版本

- **解析产物** — data/parsed/{id}/full_text.md，按原文摘要 + 解析契约校验，过期自动降级 downloaded 重解析。
- **知识产物** — data/knowledge/{id}/ 下的 experiment.json 与 report.md，按正文摘要 + LLM 身份 + 契约校验。
- **产物复用** — experiment.json 未过期即复用，不重复花这份 token（任何状态、任何入口）。
- **修复路径（report-only repair）** — analyzed/indexed 中报告缺失/为空（<30 字，M11 前历史缺陷产物）或过期：只重生成报告，indexed 不降级（降级会让重试扫描看不见）；experiment 过期才降级 parsed 重跑全链。

## 索引语义

- **indexed 严格语义** — indexed 严格表示「分析 + 索引都完成」。parsed 论文全文照样入索引（RAG 可检索）但状态保持 parsed，`pa analyze` 重试扫描仍能找到；索引失败 indexed 降回 analyzed。
- **abstract 模式** — 仅摘要论文以摘要单块入索引，不改变生命周期状态；下载成功后可升级全文索引。

## 检索（RAG）

- **两路召回** — 同一语料：向量语义召回 + BM25 词项召回，RRF 融合去重，重排模型在已召回候选内选择；无法恢复两路都没召回的块。
- **字段证据** — 实验字段绑定到原文块（页码/章节/字符区间），未复核保持 unverified；事实、原文或引用集变化会停用旧确认。

## 边界（不要过度声称）

- 批量入库/代码执行的确认钩子 ≠ 代码安全证明；相关性阈值 ≠ 事实证明；任务历史回读 ≠ 在中断点恢复模型执行。
- 阶段步数与用量检查发生在每轮开始前，不是绝对费用上限。

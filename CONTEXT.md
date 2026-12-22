# CONTEXT — 领域词汇表

架构讨论、代码命名与文档写作的统一词汇表；详细数据流与接口协议见 [docs/architecture.md](docs/architecture.md)。

## 论文生命周期与下载策略

- **论文生命周期** — 论文从入库到可问答的状态序列：`discovered` → `downloaded` → `parsed` → `indexed`（下载失败记为 `download_failed`）。每步失败保留原状态并记录错误码，支持断点续跑。
- **失败账（download counters）** — `papers` 表的 `error_code` / `download_attempts` / `last_download_at` 三列，由 `Library.record_download_attempt` 落账。元数据合并保留失败账；手动补充上传 PDF 成功后清零。首选全文地址被来源拒绝或限流时，不让兜底落地页的 `non_pdf` 覆盖真实错误原因。
- **冷却退避（cooldown）** — `services/download_policy.py` 的纯函数派生规则：瞬时失败（网络/限流/5xx/人机验证，绝不尝试绕过验证）按 `15min × 2^(n-1)` 指数退避（上限 7 天）；永久失败（来源拒绝/无候选）7 天内不自动重试。用户在「PDF 获取中心」显式勾选重试时绕过冷却。
- **需手动补充（needs manual supplement）** — 派生状态而非独立数据库状态：无开放获取线索时立即判定；来源拒绝类失败 ≥2 次、任意失败 ≥4 次判定；冷却中的瞬时失败暂不下结论。通过官方原文链接自行取得全文并上传后自动解除。

## 解析与索引产物

- **版面解析产物** — 存放于 `data/parsed/{id}/` 下的 `full_text.md`（带 `## 章节`、`<!-- p.N -->` 与 `<!-- table:id -->` 原子表格标记）与 `layout.json`（书签目录与块级归一化坐标）。
- **快速目录路径（`fast_toc_layout`）** — 阅读器首屏使用 `fast=true` 毫秒级直接读取 PDF 书签 TOC，不阻塞首屏做全篇版面分析。
- **全文模式 / 摘要模式** — 有本地 PDF 时完成解析并按章节与表格原子块入向量库；仅摘要论文以摘要单块入库支持检索，后续获取或上传全文后自动升级为全文索引。

## 混合检索（Hybrid RAG）

- **双路召回与融合** — BGE-M3 稠密向量召回 + 中英学术术语扩展 BM25 稀疏召回 → RRF 融合去重 → BGE-Reranker 精排；远端 Embedding 或 Reranker 异常时自动平滑降级至本地 BM25。
- **嵌入版本一致性（`embedding_state`）** — 向量索引记录当前 Embedding 模型签名，防止切换不同模型/维度后静默混查。
- **检索 Trace** — 每次检索记录 `dense / sparse / fused / reranked / final` 五阶段命中、耗时与降级信息，不以关键词命中率替代语义正确性。

## PaperDesk v4 工作台核心概念

- **研究课题（Project）** — 组织论文、对照阅读与研究笔记的容器；同一篇论文可跨课题复用。首次升级时自动通过 SQLite 在线备份 API 备份旧库至 `data/backups/auto-pre-v4-*/`。
- **页边高亮批注（Annotation）** — 三色高亮（`yellow` 核心结论 / `blue` 方法数据 / `red` 存疑局限）绑定原版 PDF 页码与 `[0, 1]` 归一化 `bbox` 矩形列表；点击引用可精准跳回 PDF 原句框选。
- **原文摘录卡片（`:::quote{json}`）** — 研究笔记中内嵌的结构化 Markdown 自定义块，底层无损存储论文 ID、标题、页码、归一化 `bbox` 与个人批注；AI 写作时通过 `[[QUOTE_CARD_N]]` 占位符保护，确保改写不丢失溯源能力。
- **统一流式 Agent（Stream Agent）** — 单一流式 Function-Calling ReAct 内核（`agent/stream_agent.py`，最多 8 步、10 个工具），通用科研问题直答，文献问题自主调库并区分「原文依据 `[N]`」与「Agent 延伸分析」；支持在确认需求后读/写/局部修订研究笔记并附带一键撤销快照。
- **后台流池（`LiveRun`）** — 前端 `ChatView` 维护的多并发 SSE 流映射表，使视图焦点切换与后台流式输出解耦，配合后端首包建会话与 `finally` 落盘保证切页或新建对话不丢内容。
- **多源文献检索（Literature Search）** — 统一接入 8 个开放学术数据源（OpenAlex / Semantic Scholar / Crossref / DBLP / arXiv / HF Papers / Europe PMC / CORE），支持「关键词检索」与「AI 检索」双模式、跨源 DOI/标题去重、`hot_score` 综合排序与后台保活切换。
- **双平台解耦配置** — 对话模型（`llm`）与向量/重排模型（`embedding` / `reranker`）独立存储端点与密钥并支持独立连通测试，单侧故障互不阻断。

## 工程边界（不做的事）

- 不绕过任何付费墙、机构访问控制或人机验证（CAPTCHA / Cloudflare Challenge）。
- 模型欠费、失效或不支持工具调用时不静默降级至其他模型，而是推送结构化 `ModelAccessError` 由用户决策切换。
- 步数上限（`MAX_TOOL_STEPS = 8`）与软预算检查发生在每轮开始前，不是绝对计费硬上限。

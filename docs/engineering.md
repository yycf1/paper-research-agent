# 工程实践与架构决策记录（ADR & Engineering Notes）

本文档记录 PaperDesk 在 **Agent 编排、多网关模型适配、写工具安全、跨语言检索、加载性能、流式状态一致性与富文本编辑器** 方面的关键架构决策与排障记录。

---

## ADR-01：收敛为自研原生 Function-Calling ReAct 内核

### 背景与问题
早期版本将单篇问答、课题问答、全局问答拆分为多套平行路由，前置硬编码意图分类并强制 LLM 输出单行 JSON，同时引入了重型编排框架（LangGraph）。实际使用中暴露出三个问题：
1. 用户询问通用科研概念时，因为强行进入 RAG 链路且命中率低而被机械回复“证据不足”；
2. 串行多阶段校验导致首字响应时间（TTFT）偏长；
3. 重型图状态机难以精细定制前端所需的流式事件（思考链、`step_start/step_end` 耗时、`note_action` 撤销快照、断流 `finally` 落盘）。

### 决策与实现
- **核心路径**：`src/paper_agent/agent/stream_agent.py`、`src/paper_agent/server/routes/agent_stream.py`
- 移除 LangGraph 依赖，将全部对话入口收敛为单一 `/api/agent/stream`，以轻量的原生 Function-Calling ReAct 循环（`MAX_TOOL_STEPS = 8`）替代图编排，由模型根据上下文自主决定是否检索与调用工具。
- 明确分层作答契约：通用科研问题直接流式作答；涉及文献事实时严格区分 `原文依据`（强制标注 `[N]` 出处）与 `Agent 延伸分析`。
- 传输层采用 **`POST + fetch + ReadableStream`** 手动按帧解析 SSE，而非浏览器原生 `EventSource`（仅支持 `GET`，无法携带多轮上下文/选区摘录 JSON Body，也不便于按请求精确绑定 `AbortController`）。

---

## ADR-02：混合推理模型预算控制与多网关兼容

### 背景与问题
在同时对接智谱 GLM 系列、阿里云百炼（Qwen3）、硅基流动（DeepSeek-R1）及各类 OpenAI/Anthropic 兼容网关时，出现两类高频线上异常：
1. **空回复截断**：混合推理模型的隐式思考链（`reasoning_content`）与可见正文共享同一份 `max_tokens` 配额，旧版 `2048/4096` 预算在长文写作或复杂结构化输出时会被思考过程耗尽，导致 `HTTP 200` 但 `content` 为空；
2. **扩展参数 400 碎片化**：各平台思考开关字段并不统一（`enable_thinking: bool` vs `thinking: {"type": "enabled" | "disabled"}`），部分兼容网关对非标准字段或 `stream_options` 直接返回 `HTTP 400`。

### 决策与实现
- **核心路径**：`src/paper_agent/llm.py`
- **任务分级预算**：查询改写/轻量分类显式关闭思考（`thinking=False`）；长文研究笔记撰写、跨篇对比等重输出任务统一将 `max_tokens` 提升至 `>= 8192`。
- **会话级能力探测与缓存**：`_thinking_extra_body()` 按 Base URL 与模型名自动映射对应思考开关字段；若上游返回字段不兼容的 400，捕获 `_is_extra_param_rejected` / `_is_stream_options_rejected`，剥离扩展参数立即重试，并将 `(base_url, model)` 记入内存缓存（`_NO_THINKING_EXTRA` / `_NO_STREAM_OPTIONS`），后续请求零额外探测开销。
- **结构化故障拦截**：通过 `classify_llm_error()` 将 401/403 鉴权失败、404 模型下线、1113 余额不足、429 限流、400 不支持工具调用统一映射为 `ModelAccessError`，前端直接弹出可一键切换备用模型的提示，避免静默替换模型。

---

## ADR-03：Agent 写操作安全约束、占位符保护与跨视图同步

### 背景与问题
允许 Agent 直接创建与修订研究笔记后，工具调用从只读幂等变为有状态变更事务，需要同时防范四个风险：
1. 指令模糊时盲目覆写已有笔记；
2. 全文改写破坏笔记内嵌的 `:::quote{json}...\n:::` PDF 摘录卡片，导致点击回跳 PDF 坐标永久丢失；
3. 生成效果不满意缺少回滚能力；
4. 对话页修改笔记后，侧边栏计数、研究笔记页与 PDF 侧栏「阅读笔记」内容不同步。

### 决策与实现
- **核心路径**：`src/paper_agent/agent/stream_agent.py`、`src/paper_agent/services/draft_export.py`、`web/src/v4/components/ChatNoteActionCard.tsx`、`web/src/v4/AppShell.tsx`
- **读-写分离与最小影响面**：拆分 `read_research_note` / `create_research_note` / `update_research_note`；更新提供 `append`（末尾追加）、`replace_section`（按 Markdown 标题层级精准替换指定小节）与 `replace`（全文重构），约束修改旧笔记前必须先读原文、指令宽泛先澄清。
- **确定性占位符保护**：`extract_quote_placeholders()` 在送入 LLM 前将所有 `:::quote{...}` 块替换为 `[[QUOTE_CARD_N]]` 并将摘要注入提示词供排版参考；输出结束后 `restore_quote_placeholders()` 按映射还原，若模型遗漏则自动追加至文末「原文摘录备份」，避免丢失 PDF 溯源坐标。
- **写前快照与一键撤销**：修改笔记前捕获 `previous_title` 与 `previous_content` 随 `note_action` 事件下发，前端卡片提供「打开笔记」与「撤销创建 / 撤销修改」；持久化入库时通过 `_compact_note_actions()` 裁剪冗余体积。
- **外部版本戳同步**：在 `AppShell.tsx` 维护 `notesExternalRev` 与 `readerNotebookExternalRev` 递增版本戳，任一视图变更笔记均驱动其他视图无刷新同步。

---

## ADR-04：跨语言科研检索的词面鸿沟与容错降级

### 背景与问题
科研用户常使用中文提问检索英文论文，传统 BM25 在稀疏侧几乎零重合；若检索完全强依赖远端 Embedding/Reranker API，API 欠费、限流或断网会直接导致问答不可用。

### 决策与实现
- **核心路径**：`src/paper_agent/rag/hybrid.py`、`src/paper_agent/rag/qa.py`
- 维护通用科研中英术语映射表（`BILINGUAL_ACADEMIC_TERMS`，涵盖数据集划分、评价指标、模型结构与训练术语，不绑定特定论文），中文检索自动扩展对应英文学术词并以 `_EXPANSION_WEIGHT = 0.5` 降权打分，与 BGE-M3 稠密召回做 RRF 融合后送入 Reranker 精排。
- 将对话模型与检索模型拆分为独立配置与独立测试通道；任意远程检索环节异常时自动平滑降级为本地双语扩展 BM25 并在检索 `trace` 中记录降级原因。

### 离线检索评测记录（开发集口径）
在 **7,168 个文本/表格片段**、43 道全库检索题（不限论文范围，严格要求命中目标论文及期望章节，开发评测集，非独立盲测；向量模型 `BAAI/bge-m3`，重排模型 `BAAI/bge-reranker-v2-m3`）上的对照结果如下：

| 检索方案 | Hit@1 | Hit@3 | Hit@8 | MRR | nDCG@8 |
| --- | :---: | :---: | :---: | :---: | :---: |
| BM25（无缓存 / 无双语扩展） | 18.6% | 34.9% | 48.8% | 0.287 | 0.326 |
| BM25（倒排缓存 + 双语学术词扩展） | 37.2% | 55.8% | 72.1% | 0.482 | 0.522 |
| 纯向量（BGE-M3） | 58.1% | 74.4% | 81.4% | 0.671 | 0.667 |
| 混合召回（RRF，无重排） | 46.5% | 69.8% | 79.1% | 0.592 | 0.628 |
| **混合召回 + BGE-Reranker 精排** | **72.1%** | **83.7%** | **83.7%** | **0.771** | **0.748** |

- **倒排缓存延迟基准**（7,168 片段，15 条采样查询）：未缓存全量扫描平均 `2,336.9 ms`（P95 `2,567.2 ms`），内存倒排缓存后平均 **`4.95 ms`**（P95 `9.19 ms`，加速约 `472x`，索引构建约 `3.04 s`）。
- **按论文限定范围（60 题）**：纯向量到混合重排的 `Hit@1` 由 `50.0%` 升至 `63.3%`，`MRR` 由 `0.585` 升至 `0.687`。
- **消融观察**：仅做 RRF 融合而不重排时，BM25 的字面高分片段会拉低首位精度（Hit@1 `46.5%`），引入 Cross-Encoder 重排后显著超越纯向量基线（Hit@1 `+14.0 pp`，MRR `+0.100`）。

---

## 性能调优 01：PDF 首屏加载从数十秒优化至秒级

### 根因拆解
Profile 发现点击论文打开 PDF 存在四重叠加阻塞：
1. 请求瀑布流串行：前端先等待完整 `/api/papers/{sid}`（同步读大体积 `full_text.md` + 全量扫描 Chroma）与 `/layout`（未缓存时同步做全篇 PyMuPDF 提取），之后才拉取 PDF 文件；
2. 主线程同步全页绘制：拿到 PDF 后一次性渲染整篇 20–40 页 Canvas 与 TextLayer；
3. 外部 CDN Worker 在弱网或离线环境下超时阻塞。

### 优化方案
- **核心路径**：`web/src/v4/components/PdfReaderView.tsx`、`src/paper_agent/server/routes/library.py`、`src/paper_agent/server/routes/files.py`
1. **0ms 并行拉流**：列表项透传 `hasLocalPdf`，阅读器挂载即并行调用 `pdfjsLib.getDocument()`，不等待元数据和目录接口；
2. **拆出 `lite` / `fast` 极速路径**：详情接口新增 `lite=true` 跳过正文磁盘读与 Chroma 校验；目录接口新增 `fast=true` 毫秒级直读 PDF 书签 TOC；
3. **视口懒渲染与竞态取消**：每页封装为独立 `PdfPageCanvas`，初始仅渲染目标页前后 ±1 页，其余页由 `IntersectionObserver`（`rootMargin: "500px 0px"`）按需绘制并限制 `dpr <= 2` 控制显存；缩放或跳转时主动调用 `renderTask.cancel()` 与 `textLayer.cancel()`；
4. **本地化打包 Worker + HTTP 缓存**：通过 Vite 本地打包 `pdf.worker.min.mjs` 零外网依赖，后端文件流附加 `Cache-Control: private, max-age=3600`。

---

## 性能调优 02：文献库列表秒开与服务端精准计数

### 根因与方案
- **核心路径**：`src/paper_agent/server/routes/projects_v4.py`、`web/src/v4/pages/LibraryView.tsx`
- **剥离冷 I/O**：`/api/library/all` 增加 `include_index` 开关，常规浏览传 `include_index=0` 直接跳过 ChromaDB 全量集合扫描，仅走 SQLite 查询；同时在后端统一返回 `counts`（`all / with_pdf / abstract_only / retryable / unassigned`），修复筛选切换时客户端局部统计不一致的问题。
- **SWR 缓存与无限分页**：接入 `@tanstack/react-query` 的 `useInfiniteQuery`（每页 80 条，`staleTime = 60s`，`placeholderData: keepPreviousData`），首次挂载零防抖延迟，仅在导入、删除或后台任务完成后精准 `invalidateQueries`。

---

## 一致性治理 01：SSE 多后台流池（`LiveRun`）与断流持久化

### 根因与方案
- **核心路径**：`web/src/v4/pages/ChatView.tsx`、`web/src/v4/AppShell.tsx`、`src/paper_agent/server/routes/agent_stream.py`
- **视图焦点与后台任务解耦**：在 `ChatView.tsx` 维护 `runsRef: Map<string, LiveRun>` 管理所有进行中的 SSE 流（含 `sessionId / messages / streaming / abort`）；新建对话或切换会话仅改变当前焦点，旧流在后台持续消费并标注活跃状态，PDF 右侧栏与文献检索页采用 CSS 保活避免切页中断流。
- **首包建会话 + `finally` 落盘**：后端推流第一帧即创建并返回 `session_id`，流式过程中持续缓冲输出、步骤与卡片，在 `finally` 块中即使前端断开也将已生成的有效回复安全写入 SQLite。

---

## 一致性治理 02：Tiptap 富文本状态回灌、并发写竞态与底层交互排障

### 核心路径
`web/src/v4/components/NotebookEditor.tsx`、`web/src/v4/components/PdfReaderView.tsx`、`web/src/styles/v4.css`

1. **切断受控回灌链路**：ProseMirror 内部编辑触发 `onUpdate` 回传 Markdown 给父组件后，若父组件再经 `useEffect([content])` 调 `editor.commands.setContent()` 会全量重建 DOM 并打断中文 IME 组合输入。通过维护 `lastEmittedMarkdownRef` 与显式 `externalSyncKey`（仅在切换文档、外部插入摘录或 AI 改写时递增），保证本地输入永不触发 `setContent`。
2. **并发保存防乱序与重复创建**：引入单调递增保存序号 `nbSaveSeqRef`、`lastAppliedSeqByIdRef`（丢弃慢返回的旧响应）与创建期串行锁 `inFlightCreateRef`（首次 `POST` 未返回时后续防抖保存自动 `await` 复用新 `id`）。
3. **跨平台底层交互修复**：
   - 取消外层截断宽度的居中包裹，改用 `.pd-tiptap` 自身动态对称 `padding: max(2.25rem, calc((100% - 46rem) / 2))` 并配合 `pointerdown/pointerup` 门控浮动工具条，解决从右侧空白向左拖选文字中断的问题；
   - 定义带反色外描边的内联 SVG 光标变量 `--pd-ibeam-cursor` 与显式 `caret-color`，绕开 Windows + Chromium 硬件加速合成层下原生 XOR I-beam 光标在浅色背景上变白不可见的渲染缺陷。

---

## 可扩展性评估与演进方向

当前架构以**单机零外部依赖、开箱即用**为优先目标，在百篇至千篇文献库规模下响应处于毫秒至秒级。若面向 5,000–10,000+ 篇更大规模语料，明确的演进路径包括：

1. **列表查询下推**：将 `/api/library/all` 当前在内存中的关键词匹配与多维排序下推至 **SQLite FTS5 全文索引 + 联合索引分页（`WHERE / ORDER BY / LIMIT OFFSET`）**；
2. **稀疏检索持久化**：将进程内 BM25 倒排缓存迁移至 SQLite FTS5 或独立检索引擎（如 Qdrant / Meilisearch），降低冷启动内存占用；
3. **任务队列持久化**：将当前进程内线程池执行的批量解析、向量化与 PDF 获取任务演进为持久化 SQLite 任务队列，支持服务重启后自动续跑。

# PaperDesk 系统架构与核心协议设计

PaperDesk 是面向个人科研场景的本地优先文献阅读与智能体工作台，采用 **FastAPI + SQLite + ChromaDB + React 19 + TypeScript 6 + Tiptap v3 + PDF.js** 前后端一体化架构。本文档从模块职责、Agent 工具循环、混合检索链路、版面解析溯源、多源检索与下载状态机、数据安全隔离六个维度说明系统设计。

---

## 1. 总体分层与模块职责

| 层级 | 关键路径 | 职责边界 |
| --- | --- | --- |
| 启动入口 | `src/paper_agent/cli/core.py`、`启动演示.ps1` | 仅保留 `pa serve` 与 `pa version`；同端口托管 `/api` 与 `web/dist` 静态产物 |
| Web API 层 | `src/paper_agent/server/app.py`、`server/routes/` | 收敛为 6 组核心路由：`library`、`files`、`sessions`、`settings`、`projects_v4`、`agent_stream` |
| 流式 Agent | `src/paper_agent/agent/stream_agent.py` | 原生 Function-Calling ReAct 循环（最多 8 步），统一管理 10 个工具与 SSE 事件流 |
| LLM 适配层 | `src/paper_agent/llm.py`、`anthropic_messages.py` | 统一封装 OpenAI / Anthropic 协议、多网关思考参数自适应、指数退避重试与结构化错误分类 |
| 混合检索层 | `src/paper_agent/rag/` | BGE-M3 向量召回 + 中英双语学术术语扩展 BM25 + RRF 融合 + BGE-Reranker 精排 + 自动降级 |
| 版面解析层 | `src/paper_agent/parsing/`、`services/fast_ingest.py` | PyMuPDF 双栏重排、完整表格原子分块、`layout.json` 书签目录与 PDF 归一化 `bbox` 反查 |
| 检索与获取层 | `src/paper_agent/sources/`、`services/discovery_agent.py`、`services/download_policy.py` | 8 源并发文献检索、跨源去重与 `hot_score` 排序、PDF 获取中心冷却退避与手动补充判定 |
| 笔记与对比层 | `src/paper_agent/services/comparison_v4.py`、`services/draft_export.py` | 跨篇结构化对比（含实验可比性提示）、`:::quote` 占位符无损保护的 AI 写作与 `.md` 导出 |
| 数据持久层 | `library.py`、`projects.py`、`chatstore.py` | 统一存储于 `data/library.db`（文献账本、课题、批注、笔记、会话与卡片）与 `data/db/`（ChromaDB） |
| 前端工作台 | `web/src/v4/` | 文献库、原版 PDF 阅读（高亮批注/阅读笔记/论文问答）、流式对话、Tiptap 研究笔记、文献检索与设置 |

---

## 2. 统一流式 ReAct Agent 与 SSE 协议

### 2.1 执行时序

```mermaid
sequenceDiagram
    participant U as 用户界面 (ChatView / LiveRun)
    participant R as FastAPI (/api/agent/stream)
    participant A as StreamAgent (ReAct Loop)
    participant T as 10 个本地/外部工具
    participant DB as SQLite (chat_sessions)

    U->>R: POST /api/agent/stream (message, scope, model)
    R->>DB: 首包立即创建/确认 session_id
    R-->>U: SSE event: session
    R->>A: 启动流式工具循环 (step = 1..8)
    loop 最多 MAX_TOOL_STEPS = 8 步
        A-->>U: SSE event: thinking (如有思考链)
        A->>T: 自主发起 Function Call
        A-->>U: SSE event: step_start
        T-->>A: 返回结构化证据 / 对比表 / 检索结果 / 笔记快照
        A-->>U: SSE event: step_done + citations / comparison / discovery / note_action
    end
    A-->>U: SSE event: token (流式正文：原文依据 [N] + 延伸分析)
    A-->>U: SSE event: done
    Note over R,DB: finally 块保障：无论正常结束还是客户端中途断开，<br/>均将已生成的正文、引用、步骤与精简后的卡片安全落盘
    R->>DB: 持久化本轮消息与结构化元数据
```

### 2.2 Agent 工具清单（10 工具闭环）

| 分类 | 工具名称 | 职责与安全边界 |
| --- | --- | --- |
| **范围与结构** | `list_scope_papers` | 查看当前阅读范围或课题下的论文列表（`paper_id`、年份、全文状态、摘要预览） |
| | `read_paper_outline` | 毫秒级读取指定论文的章节目录（TOC）、总页数与表格分布页码 |
| **证据检索** | `search_library_chunks` | 混合语义 + 双语 BM25 检索论文分块、完整 Markdown 表格与 PDF 高亮批注 |
| | `read_paper_pages` | 按页码区间逐段精读（单次最多连读 4 页），用于核对公式、算法与实验表 |
| | `search_research_notes` | 检索用户「研究笔记」与 PDF 高亮批注，返回可点击跳转笔记的 `[N]` 引用 |
| **笔记读写** | `read_research_note` | 读取目标笔记完整 Markdown 与标题结构（改写已有笔记前强制先读后改） |
| | `create_research_note` | 创建 GFM Markdown 研究笔记并同步至所有视图，卡片提供「打开笔记 / 撤销创建」 |
| | `update_research_note` | 支持 `append`（续写）、`replace_section`（按标题局部替换）、`replace`（全文重构），写前自动记录撤销快照 |
| **高阶研究** | `compare_selected_papers` | 对 2–6 篇论文生成结构化跨篇对比矩阵并标注实验条件可比性差异 |
| | `discover_external_papers` | 拆解检索式并并发查询已启用学术数据源，返回评分结果供对话内直接勾选入库 |

### 2.3 统一 SSE 事件契约

前端通过 `POST + fetch + ReadableStream` 消费标准化事件帧：

| 事件类型 | 用途与前端响应 |
| --- | --- |
| `session` | 首帧返回 `session_id`，确保后台流与会话列表立即可追踪 |
| `thinking` | 增量推送推理模型的思考片段，前端渲染为可折叠思考链 |
| `step_start` / `step_done` | 推送可读步骤名、结果摘要与耗时（ms），实时驱动工具步骤时间轴 |
| `citations` | 下发 `[N]` 编号对应的论文 `source_id`、页码、章节、片段或笔记 ID，支持点击回跳 |
| `comparison` / `discovery` | 下发结构化跨篇对比卡片与多源论文发现卡片，支持一键写入笔记或勾选入库 |
| `note_action` | 下发笔记创建/修改摘要与改前快照（`previous_title` / `previous_content`），同时触发全应用跨视图版本戳同步 |
| `model_error` | 下发结构化 `ModelAccessError` 故障码与备用模型清单，弹出可一键切换模型的横幅 |
| `token` / `done` / `error` | 正文流式增量、结束统计与异常终止信号 |

---

## 3. 跨语言混合检索（Hybrid RAG）与降级链路

```mermaid
flowchart LR
    Q["用户查询 Query<br/>(中文或英文)"] --> V["visible_paper_ids<br/>过滤软删除与作用域"]
    V --> SP["稀疏召回 · 本地 BM25<br/>中英学术术语扩展 (_EXPANSION_WEIGHT=0.5)<br/>标题加权 + 内存倒排缓存"]
    V --> DE{"稠密召回 · BGE-M3<br/>校验 embedding_state 版本"}
    DE -->|"正常"| FUSE["RRF 融合去重<br/>(Reciprocal Rank Fusion)"]
    DE -->|"API 超时 / 欠费 / 断网"| FB["自动降级：仅保留 BM25<br/>并在 trace.errors 记录"]
    SP --> FUSE
    SP --> FB
    FUSE --> RR{"BGE-Reranker 精排"}
    RR -->|"正常"| OUT["Top-K 高相关原文块<br/>+ 同步融合研究笔记与高亮批注"]
    RR -->|"服务异常"| OUT
    FB --> OUT
```

关键设计点：
1. **中英学术术语扩展**：`rag/hybrid.py` 内置通用科研概念中英映射表（覆盖数据集划分、评价指标、模型架构、损失函数、常见科研任务等通用词，不硬编码单篇论文专词），扩展词以 `0.5` 降权参与 BM25 打分，解决中文提问检索英文正文时的词面零重合问题。
2. **嵌入版本一致性保护**：向量索引写入当前 Embedding 模型签名（`embedding_state`），切换不同向量模型后若检测到签名冲突明确提示重索引，避免不同向量空间静默混查。
3. **可观测性 Trace**：每次检索记录 `dense / sparse / fused / reranked / final` 五阶段命中列表、耗时（ms）与降级错误，便于离线评估与问题排查。

---

## 4. 版面感知 PDF 解析与归一化 `bbox` 溯源

1. **双栏重排与表格原子化（`parsing/pdf.py`、`rag/splitter.py`）**
   - 摒弃 `get_text("text", sort=True)` 造成的双栏正文交错，改用块级 `get_text("dict")` 按中间留白检测栏分割线实现栏优先阅读序重排，并处理跨行连字符断词。
   - 识别完整表格并用 `<!-- table:id --> ... <!-- /table -->` 标记，分块器将整张表格作为不可切分的原子块（`kind="table"`）入库，防止实验对比数值在切块边界丢失表头或错位。
   - 正文保留 `## 章节` 与 `<!-- p.N -->` 锚点，每块记录 `paper_id / title / section / page / kind / bbox` 元数据。
2. **快慢分离的目录加载（`services/fast_ingest.py`）**
   - 阅读器首屏调用 `fast=true` 路径直接毫秒级读取 PDF 书签（TOC），不阻塞首屏做全篇布局提取；后台入库任务异步完成完整解析与向量索引。
3. **跨分辨率归一化 `bbox` 双向映射**
   - 坐标统一归一化为 `[0, 1]` 相对页宽/页高比例，消除不同浏览器缩放比例与高分屏 DPR 偏移。
   - **读 → 写**：PDF.js 划词通过 `range.getClientRects()` 换算为归一化矩形存入 `annotations` 与 `:::quote{json}` 卡片。
   - **问 → 读**：点击回答引用 `[N]` 时调用 `/api/papers/{sid}/locate`，服务端通过 PyMuPDF 在对应页反查精确归一化 `bbox`，阅读器平滑滚动并触发 `v4-bbox-focus` 高亮动画。

---

## 5. 多源文献检索与 PDF 获取状态机

### 5.1 8 大开放学术数据源能力矩阵

| 数据源 | 默认启用 | 可选 API Key | 中文支持 | 特色元数据与用途 |
| --- | :---: | :---: | :---: | --- |
| **OpenAlex** | 是 | `OPENALEX_API_KEY` | 支持 | 开放学术图谱、被引数、近年被引、开放获取 PDF 链接 |
| **Semantic Scholar** | 是 | `S2_API_KEY` | 支持 | 全学科检索、高影响力引用（`influential_citations`）与 OA PDF |
| **Crossref** | 是 | 无需 | 支持 | 权威 DOI 期刊与会议题录（覆盖大量中英文期刊） |
| **DBLP** | 是 | 无需 | 英文为主 | 计算机领域顶会/顶刊结构化题录 |
| **arXiv** | 是 | 无需 | 英文为主 | 计算机/数学/物理预印本，直出开放 PDF |
| **HF Papers** | 是 | 无需 | 英文为主 | AI 前沿论文，提供社区点赞（`upvotes`）与 arXiv PDF |
| **Europe PMC** | 是 | 无需 | 英文为主 | 生物医学与生命科学全文库（含 PubMed 镜像） |
| **CORE** | 否（配 Key 启用） | `CORE_API_KEY` | 支持 | 全球开放获取 PDF 仓储（未配 Key 易限流故默认关闭） |

- **双模式并发流式检索**：`fast` 模式免 LLM 阻塞并发拉取多源并按源增量返回，支持分页与大结果集；`ai` 模式先拆解互补检索式（中文输入自动保留中文原词兼顾中文期刊），并发返回结果后异步补充前排论文 AI 评分与推荐理由，也支持对任意结果集按需触发 `POST /api/discover/score`。
- **跨源去重与综合热度**：按 DOI 与归一化标题自动合并重复条目（补全 venue、取最大被引、合并开放 PDF 链接与命中源标签），并计算 `hot_score`（结合年均被引速率、近两年被引、高影响力引用、社区点赞与近一年新作加权）替代学术 API 普遍缺失的下载量指标。

### 5.2 PDF 获取中心失败账与指数退避状态机

所有下载失败均统一落账于 `papers` 表的 `error_code / download_attempts / last_download_at` 三列，由纯函数模块 `services/download_policy.py` 派生决策：

```mermaid
stateDiagram-v2
    [*] --> 可尝试: 含 PDF 直链 / DOI / 可查 OA 源
    [*] --> 需手动补充: 无任何 OA 全文线索
    可尝试 --> 已获取全文: 下载成功并校验为合法 PDF<br/>(失败账清零 + 触发快速解析索引)
    可尝试 --> 瞬时冷却: 网络超时 / HTTP 429 / 5xx / 人机验证
    可尝试 --> 永久受限: 来源拒绝 (401/403 订阅墙) / 无可用副本
    瞬时冷却 --> 可尝试: 退避到期 (15min × 2^(n-1), 上限 7 天)<br/>或用户显式勾选重试
    瞬时冷却 --> 需手动补充: 累计失败 >= 4 次
    永久受限 --> 需手动补充: 来源拒绝 >= 2 次 (7 天内不自动重试)
    需手动补充 --> 已获取全文: 通过官方链接获取后手动上传<br/>(失败账清零)
```

---

## 6. 存储隔离、安全与静态缓存架构

- **数据隔离边界**：运行时所有状态集中在 `data/`（`library.db`、`db/`、`papers/`、`parsed/`、`settings.json`），与代码仓库完全解耦；首次访问 v4 课题迁移时使用 SQLite 在线备份 API 自动备份旧库至 `data/backups/auto-pre-v4-*/`。
- **双模式运行安全**：
  - 本机工作区（`pa serve --no-login`）：通过 `TrustedHostMiddleware` 限制 `127.0.0.1 / localhost`，并拦截跨站 `Origin` 与 `Sec-Fetch-Site: cross-site` 请求，防止本机服务遭恶意网页 CSRF。
  - 远端/公网部署（默认开启鉴权）：在应用层统一校验会话 Cookie，未登录业务 `/api/*` 统一返回 `401`。
- **静态资源分级缓存**：带内容哈希的 `/assets/*` 返回 `Cache-Control: public, max-age=31536000, immutable`，入口 `index.html` 返回 `Cache-Control: no-cache`；PDF 二进制流附加 `private, max-age=3600`，同时注册 `.mjs` MIME 类型避免 Windows 环境下 PDF.js ES Module Worker 加载受阻。

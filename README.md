# PaperDesk · 个人科研文献库智能体

> 本地优先的个人科研文献管理与可溯源流式 Agent 工作台 —— 打通 **多源文献检索 → PDF 自动化获取与管理 → 原版 PDF 精读与高亮批注 → 流式多工具 Agent 问答 → Tiptap 研究笔记与 AI 协同写作** 完整闭环。

[![CI](https://github.com/yycf1/paper-research-agent/actions/workflows/ci.yml/badge.svg)](https://github.com/yycf1/paper-research-agent/actions/workflows/ci.yml)
![Python](https://img.shields.io/badge/Python-3.11%2B-3776AB)
![FastAPI](https://img.shields.io/badge/FastAPI-0.115%2B-009688)
![React](https://img.shields.io/badge/React-19-149ECA)
![TypeScript](https://img.shields.io/badge/TypeScript-6-3178C6)
![Tests](https://img.shields.io/badge/pytest-182%20passed-2ea44f)
![License](https://img.shields.io/badge/License-MIT-blue)

[核心能力](#核心能力与技术亮点) · [界面预览](#界面预览) · [系统架构](#系统架构) · [工程实践与架构决策](#工程实践与架构决策) · [技术栈](#技术栈) · [快速开始](#快速开始) · [延伸文档](#延伸文档)

---

## 核心能力与技术亮点

PaperDesk 不是简单的“向量库 + Chat 包装壳”，而是针对科研真实工作流中的**幻觉溯源、跨语言检索、混合推理模型适配、多源并发限流、复杂编辑器状态一致性与大文档首屏性能**进行了系统化工程落地：

- **原生流式 Function-Calling ReAct Agent（10 工具闭环）**
  - 自研轻量多步工具决策内核（`MAX_TOOL_STEPS = 8`），基于 `POST + fetch + ReadableStream` 统一推送思考链、步骤耗时、引用证据、跨篇对比表、文献检索卡片与笔记写前快照。
  - **智能分层作答**：通用科研概念直接流式解答；涉及文献事实时自主组合目录大纲、混合检索、按页精读与笔记检索，回答严格区分 **`原文依据`（带 `[N]` 可点击出处）** 与 **`Agent 延伸分析`**。
- **跨语言混合检索（Hybrid RAG）与自动降级**
  - 结合 **BGE-M3 稠密向量召回 + 中英双语学术术语扩展 BM25 稀疏召回 + RRF 融合 + BGE-Reranker 精排**，有效缓解“中文提问检索英文论文”的词面鸿沟；同步融合用户「研究笔记」与「PDF 高亮批注」。
  - 对话模型（LLM）与检索模型（Embedding / Reranker）完全解耦配置；云端检索通道故障时自动平滑降级至本地 BM25，确保核心问答不中断。
- **版面感知 PDF 解析与归一化 `bbox` 证据回跳**
  - 基于 PyMuPDF 实现双栏阅读序重排与完整表格原子分块（保留跨行/跨列实验数据不被切碎），提取章节 TOC 与页码锚点。
  - 采用 `[0, 1]` 归一化矩形坐标双向定位：无论点击回答中的 `[N]` 引用徽标还是笔记中的原文摘录卡片，均直接跳转原版 PDF 对应页并叠加高精度高亮框核验。
- **8 源并发文献检索与 PDF 获取中心**
  - 统一接入 **OpenAlex、Semantic Scholar、Crossref、DBLP、arXiv、HF Papers、Europe PMC、CORE** 8 个学术数据源（另内置 22 个常用学术网站带词跳转），支持 **关键词流式直搜** 与 **AI 检索式拆解/相关性评分** 双模式、跨源 DOI/标题去重及综合热度（`hot_score`）排序，支持切换页面后台保活运行。
  - 配套 **PDF 获取中心**：按错误类型执行指数退避冷却（`15min × 2^(n-1)`，上限 7 天），自动分桶管理「建议尝试」与「上次受限」，支持勾选批量获取、删除与官方原文链接直达手动补充。
- **Tiptap v3 双向无损研究笔记与可撤销 AI 写作**
  - 原生存储 GFM Markdown + 自定义 `:::quote{json}` PDF 摘录卡片；支持对话中让 Agent 自主读取、新建或按标题局部修订（`append` / `replace_section` / `replace`）笔记，修改前自动保存撤销快照。
  - 笔记页 AI 写作通过 `[[QUOTE_CARD_N]]` 确定性占位符保护结构化摘录卡片，确保 LLM 改写 100% 不丢失 PDF 溯源坐标，并支持一键撤销与 `.md` 导出。
- **全栈性能与异步状态治理**
  - PDF 首屏通过 `0ms` 并行二进制流加载 + `lite/fast` 快慢接口拆分 + `IntersectionObserver` 视口懒渲染 + 本地打包 Worker 优化至秒级；文献库列表剥离 ChromaDB 全表扫描并接入 TanStack Query 缓存。
  - 对话流通过前端 `LiveRun` 后台流池与后端「首包建会话 + `finally` 断流落盘」机制，切换标签页或新建对话均不丢流式输出。

---

## 界面预览

### 1. 文献库管理与批量治理
统一管理本地全文 PDF 与仅摘要文献，支持服务端分桶计数、课题分组、快捷检索与自动获取 PDF 入口，底部常驻全局文献问答栏与模型切换器。

![PaperDesk 文献库工作台](docs/images/01-library.png)

### 2. 原版 PDF 精读与阅读笔记对照
基于 PDF.js 渲染原版学术 PDF，左侧划词三色高亮批注并记录归一化 `bbox`，右侧同步对照「高亮批注 / 阅读笔记 / 论文问答」三视图，点击原文摘录卡片可精准回跳对应页码与位置。

![PaperDesk 原版 PDF 精读与阅读笔记对照](docs/images/02-pdf-reader.png)

### 3. 流式多工具 Agent 问答与证据溯源
实时展示工具调用轨迹与耗时（如毫秒级目录大纲查询 + 混合语义与关键词检索），回答自动分层呈现「原文依据」与可交互的 `[N]` 引用徽标，支持点击跳转 PDF 原文核对。

![PaperDesk 流式 Agent 问答与溯源引用](docs/images/03-agent-chat.png)

### 4. 研究笔记（Tiptap v3）与 PDF 高亮素材联动
支持标准 GFM Markdown 与自定义 PDF 原文摘录卡片无损互转，右侧实时联动三色 PDF 高亮素材一键插入正文，顶部支持「AI 写作（无损保护摘录卡 + 可撤销）」与 `.md` 导出。

![PaperDesk Tiptap 研究笔记与高亮素材](docs/images/04-notebook.png)

### 5. 多源文献检索与常用学术网站
支持「关键词检索 / AI 检索」双模式、8 大开放学术数据源按需勾选并发检索、多维度排序与后台保活，同时聚合 22 个主流中外文学术平台支持带词直达。

![PaperDesk 多源文献检索与常用学术网站](docs/images/05-search.png)

---

## 系统架构

```mermaid
flowchart TB
    subgraph FE["前端工作台 · React 19 + TypeScript 6 + Vite 8"]
        direction LR
        UI_Lib["文献库与 PDF 获取中心<br/>(TanStack Query)"]
        UI_PDF["原版 PDF 阅读器<br/>(PDF.js + BBox 高亮)"]
        UI_Chat["流式 Agent 对话<br/>(LiveRun 后台流池)"]
        UI_Note["研究笔记编辑器<br/>(Tiptap v3 + :::quote)"]
        UI_Search["多源文献检索<br/>(Keep-Alive 并发)"]
    end

    subgraph API["FastAPI 服务层 · 同端口托管 /api 与 web/dist"]
        direction LR
        Routes["6 组精简 REST / SSE 路由<br/>library · files · sessions · settings · projects_v4 · agent_stream"]
        Jobs["后台任务执行器<br/>快速解析索引 / 批量 PDF 获取"]
    end

    subgraph CORE["核心引擎 · src/paper_agent"]
        direction LR
        Agent["流式 ReAct Agent<br/>(10 工具 · MAX 8 步 · 快照撤销)"]
        RAG["跨语言混合检索<br/>(BGE-M3 + 双语 BM25 + RRF + Rerank)"]
        Parser["版面感知解析器<br/>(PyMuPDF 双栏重排 · 表格原子块)"]
        Discover["8 源并发检索引擎<br/>(去重融合 · hot_score · 指数退避下载)"]
    end

    subgraph STORE["本地持久层 · data/"]
        direction LR
        SQLite[("SQLite (library.db)<br/>文献 · 课题 · 批注 · 笔记 · 会话")]
        Chroma[("ChromaDB (data/db)<br/>语义向量索引")]
        FS[("本地文件存储<br/>PDF 原文 · layout.json · full_text.md")]
    end

    subgraph EXT["外部依赖（解耦配置 · 单点故障隔离）"]
        direction LR
        LLM["对话模型网关<br/>(OpenAI / Anthropic 兼容)"]
        EMB["Embedding / Reranker<br/>(独立密钥 · 失败自动降级本地 BM25)"]
        SRCS["8 大开放学术数据源<br/>(OpenAlex · S2 · Crossref · DBLP · arXiv · HF · EPMC · CORE)"]
    end

    FE -->|"REST / POST SSE"| API
    API --> CORE
    Agent --> RAG
    Agent --> Discover
    Agent --> SQLite
    RAG --> Chroma
    RAG --> SQLite
    Parser --> FS
    Discover --> SRCS
    Agent --> LLM
    RAG --> EMB
    Jobs --> Parser
    Jobs --> Discover
```

完整模块边界、10 个 Agent 工具规范、SSE 事件协议与下载冷却状态机见 **[docs/architecture.md](docs/architecture.md)**。

---

## 工程实践与架构决策

以下为项目演进过程中解决的核心工程难题，完整根因分析、代码实现与权衡取舍见 **[docs/engineering.md](docs/engineering.md)**：

| 领域 | 核心问题 | 关键工程解法 |
| --- | --- | --- |
| **Agent 架构** | 旧版前置规则分类动辄拒答，重型编排框架增加流式控制复杂度 | 收敛为自研原生 Function-Calling ReAct 循环（`stream_agent.py`），统一 SSE 协议与 10 工具闭环 |
| **LLM 工程** | 混合推理模型（GLM / Qwen3 / R1）思考链耗尽 `max_tokens` 致空回复；多网关扩展参数报 400 | 任务分级预算（长文写作 `>= 8192`）+ 网关思考开关自动映射与会话级黑名单缓存 + `ModelAccessError` 精确拦截 |
| **写工具安全** | Agent 改写笔记易盲改覆盖、破坏 `:::quote` 摘录卡、无法回滚 | 读-写分离 + `replace_section` 局部修改 + `[[QUOTE_CARD_N]]` 占位符保护 + 写前快照一键撤销 + 跨视图版本戳同步 |
| **跨语言 RAG** | 中文问英文论文词面零重合；云端 Embedding/Reranker 故障阻断问答 | 通用中英科研术语降权扩展 BM25 + BGE-M3 + RRF + Reranker；双平台解耦与远程故障自动降级至本地 BM25 |
| **全栈性能** | PDF 首屏打开耗时数十秒；335 篇文献库切页反复全量重拉 | `0ms` 并行拉流 + `lite/fast` 接口拆分 + `IntersectionObserver` 视口懒渲染；剥离 Chroma 全表扫描 + TanStack Query 缓存 |
| **流式一致性** | 问答中途切标签或新建对话导致流式输出蒸发 | 前端 `LiveRun` 多后台流池化 + 组件保活；后端首包建会话 + `finally` 断流安全落盘 |
| **编辑器排障** | ProseMirror 受控回灌打断中文 IME；并发保存乱序；右向左拖选断开与 Windows 光标隐身 | `lastEmittedMarkdownRef` + `externalSyncKey` 切断回灌；单调保存序号 + 创建期串行锁；动态对称 Padding 与双描边 SVG 光标 |

---

## 技术栈

| 层级 | 技术选型 | 说明 |
| --- | --- | --- |
| **后端服务** | Python 3.11+ · FastAPI · Uvicorn · Typer | 同端口托管 `/api` 与 `web/dist`；本机回环同源防护 + 可选公网登录守卫 |
| **Agent 与 RAG** | OpenAI / Anthropic SDK · ChromaDB · 自研双语 BM25 + RRF | 原生 Tool-Use 流式循环、结构化错误分类、检索全链路 Trace |
| **文档解析与数据源** | PyMuPDF (`fitz`) · `httpx` · `python-docx` | 双栏阅读序、表格原子分块、`bbox` 坐标定位、8 源异步并发适配器 |
| **前端工作台** | React 19 · TypeScript 6 · Vite 8 · Tailwind CSS v4 | TanStack Query v5 · PDF.js v6 · Tiptap v3 · KaTeX · Lucide |
| **质量保障** | `pytest`（182 passed）· `oxlint` · `tsc -b` · GitHub Actions CI | Python 3.11 / 3.13 矩阵测试 + Node 22 前端 lint 与构建双通道校验 |

---

## 快速开始

### 环境要求

- **Python 3.11+**（推荐使用 [`uv`](https://docs.astral.sh/uv/) 管理虚拟环境）
- 直接运行内置已构建的 `web/dist` **无需 Node.js**；二次开发前端需 **Node.js 20+**

### Windows 一键启动

```powershell
.\启动演示.ps1
```

启动后浏览器访问 `http://127.0.0.1:8000`（首次使用在左下角「设置」中配置对话模型 API Key 即可；向量/重排与学术数据源 Key 均为可选）。

### 通用命令行安装与运行（macOS / Linux / Windows）

```bash
# 1. 克隆仓库并安装后端依赖
git clone https://github.com/yycf1/paper-research-agent.git
cd paper-research-agent
uv sync --locked

# 2. 启动本机工作台服务（仅监听 127.0.0.1，免登录并开启同源防护）
uv run pa serve --host 127.0.0.1 --port 8000 --no-login
```

> 可选：复制 `.env.example` 为 `.env` 填入环境变量，或直接通过 Web「设置」页可视化管理（密钥保存在被 `.gitignore` 忽略的 `data/settings.json` 中）。

### 前端开发与自动化测试

```bash
# 后端全量测试（离线夹具 + Mock，不消耗真实模型 API 费用）
uv run pytest -q

# 前端开发、静态检查与生产构建
cd web
npm ci
npm run dev      # 开发模式（Vite HMR）
npm run lint     # oxlint 静态检查
npm run build    # TypeScript 编译检查 + 生产构建至 web/dist
```

---

## 项目结构

```text
paper-research-agent/
├── src/paper_agent/              # 后端核心（64 个 Python 模块）
│   ├── agent/stream_agent.py     # 流式 Function-Calling ReAct Agent 内核（10 工具）
│   ├── rag/                      # 混合检索（hybrid / embedder / reranker / splitter / vectorstore / tracing）
│   ├── parsing/                  # PyMuPDF 版面感知 PDF 解析与 DOCX 解析
│   ├── sources/                  # 8 个开放学术数据源统一适配器（OpenAlex / S2 / Crossref / DBLP / arXiv / HF / EPMC / CORE）
│   ├── services/                 # 多源检索、下载冷却策略、快速入库、跨篇对比、AI 写作与导出
│   ├── server/                   # FastAPI 工厂、6 组核心路由、同源/登录守卫、后台任务执行器
│   ├── cli/                      # 精简 CLI 入口（pa serve / pa version）
│   └── llm.py / library.py / projects.py / chatstore.py
├── web/src/v4/                   # 前端工作台（29 个 TS/TSX 模块）
│   ├── pages/                    # LibraryView / ChatView / NotebookView / SearchView / SettingsView
│   ├── components/               # PdfReaderView / PdfFetchModal / NotebookEditor / Chat*Card / ConfirmDialog
│   └── api.ts / notebookMarkdown.ts / academicPortals.ts / paperLinks.ts
├── tests/                        # 182 条自动化测试（路由、Agent、混合检索、解析、下载策略、源解析）
├── docs/                         # 架构设计、工程实践与界面预览
└── .github/workflows/ci.yml      # Python 3.11/3.13 + Node 22 双通道 CI
```

---

## 工程边界说明

- **本地优先与隐私边界**：全部运行数据（`data/library.db`、`data/db/`、PDF 原文与 `data/settings.json`）均落盘于本地 `data/` 目录且严格排除在 Git 之外，不会向第三方同步个人文献库。
- **反静默降级与诚实容错**：对话模型欠费、失效或不支持工具调用时抛出结构化 `ModelAccessError` 引导切换，不静默替换低配模型；远程 Embedding / Reranker 不可用时自动降级本地 BM25 并在检索 trace 中显式记录。
- **合规获取全文**：PDF 自动获取仅访问开放获取（OA）链接与合法开放仓储，遇到机构订阅墙或人机验证时记录状态并引导用户通过官方原文链接自行获取上传，不绕过任何付费墙或反爬验证。

---

## 延伸文档

- [系统架构与协议设计（docs/architecture.md）](docs/architecture.md)
- [工程实践与架构决策记录（docs/engineering.md）](docs/engineering.md)
- [领域词汇表（CONTEXT.md）](CONTEXT.md)
- [贡献指南与开发规范（CONTRIBUTING.md）](CONTRIBUTING.md)

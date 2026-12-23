# PaperDesk · 科研文献智能体

> 本地运行的科研文献管理与流式 Agent 工作台，涵盖 **多源文献检索、PDF 自动获取、原版 PDF 精读批注、带出处问答与 Markdown 研究笔记写作**。

[![CI](https://github.com/yycf1/paper-research-agent/actions/workflows/ci.yml/badge.svg)](https://github.com/yycf1/paper-research-agent/actions/workflows/ci.yml)
![Python](https://img.shields.io/badge/Python-3.11%2B-3776AB)
![FastAPI](https://img.shields.io/badge/FastAPI-0.115%2B-009688)
![React](https://img.shields.io/badge/React-19-149ECA)
![TypeScript](https://img.shields.io/badge/TypeScript-6-3178C6)
![Tests](https://img.shields.io/badge/pytest-182%20passed-2ea44f)
![License](https://img.shields.io/badge/License-MIT-blue)

[核心功能](#核心功能) · [界面预览](#界面预览) · [系统架构](#系统架构) · [工程实践与架构决策](#工程实践与架构决策) · [技术栈](#技术栈) · [快速开始](#快速开始) · [延伸文档](#延伸文档)

---

## 核心功能

- **流式多工具 ReAct Agent**
  - 基于原生 Function Calling 实现多步工具调用循环（`MAX_TOOL_STEPS = 8`），通过 `POST + fetch + ReadableStream` 实时推送思考过程、工具耗时、引用出处、跨篇对比表、文献检索卡片与笔记改前快照。
  - 通用科研问题直接流式作答；涉及文献事实时自主组合目录大纲、混合检索、按页精读与笔记检索，回答区分 **`原文依据`（带 `[N]` 可点击出处）** 与 **`Agent 延伸分析`**。
- **跨语言混合检索与自动回退**
  - 结合 **BGE-M3 向量召回 + 倒排缓存双语扩展 BM25 + RRF 融合 + BGE-Reranker 重排**，缓解中文提问检索英文论文时的词面不重合问题，并同步检索用户研究笔记与 PDF 高亮批注。
  - 对话模型（LLM）与向量/重排模型独立配置；远程检索服务异常时自动回退至本地 BM25，不影响基础检索与问答。
- **PDF 解析与原文坐标回跳**
  - 基于 PyMuPDF 重排双栏阅读序并将完整表格作为独立块切分（避免跨行/跨列实验数据被切碎），提取章节目录与页码锚点。
  - 采用 `[0, 1]` 归一化矩形坐标定位：点击回答中的 `[N]` 引用编号或笔记里的原文摘录卡，均可跳回原版 PDF 对应页并高亮原句位置。
- **8 源并发文献检索与 PDF 获取**
  - 统一接入 **OpenAlex、Semantic Scholar、Crossref、DBLP、arXiv、HF Papers、Europe PMC、CORE** 8 个开放数据源（另内置 22 个常用学术网站带词跳转），支持 **关键词直搜** 与 **AI 检索式拆解 / 相关性评分** 双模式、跨源 DOI/标题去重及综合热度排序，切页时后台保持运行。
  - 配套 **PDF 获取中心**：下载失败按错误类型执行指数退避冷却（`15min × 2^(n-1)`，上限 7 天），自动区分「建议尝试」与「上次受限」，支持勾选批量重试或通过官方原文链接手动补充上传。
- **Tiptap v3 研究笔记与可撤销 AI 写作**
  - 原生读写 GFM Markdown 与自定义 `:::quote{json}` PDF 摘录卡片；支持在对话中让 Agent 先读原文再新建或按章节局部修订（`append` / `replace_section` / `replace`）笔记，修改前自动保存撤销快照。
  - 笔记页 AI 写作通过 `[[QUOTE_CARD_N]]` 占位符暂存结构化摘录卡片，输出后按映射还原，避免改写丢失 PDF 跳转坐标，支持一键撤销与 `.md` 导出。
- **加载速度与流式状态保持**
  - PDF 阅读器挂载即并行拉取二进制流，配合 `lite/fast` 轻量接口拆分、`IntersectionObserver` 视口懒渲染与本地打包 Worker，将首屏加载缩至 1 秒内；文献库列表跳过 ChromaDB 全表扫描并接入 TanStack Query 缓存。
  - 前端维护 `LiveRun` 多后台流池，后端首包创建会话并在 `finally` 中断流落盘，切换标签页或新建对话不丢已生成内容。

---

## 界面预览

### 1. 文献库管理与批量筛选
统一管理本地全文 PDF 与仅摘要文献，支持服务端分桶计数、课题分组、快捷检索与自动获取 PDF 入口，底部常驻文献问答栏与模型切换器。

![PaperDesk 文献库工作台](docs/images/01-library.png)

### 2. 原版 PDF 精读与阅读笔记对照
基于 PDF.js 渲染原版学术 PDF，左侧划词三色高亮批注并记录归一化 `bbox`，右侧同步对照「高亮批注 / 阅读笔记 / 论文问答」三视图，点击原文摘录卡片可跳回对应页码与位置。

![PaperDesk 原版 PDF 精读与阅读笔记对照](docs/images/02-pdf-reader.png)

### 3. 流式多工具 Agent 问答与出处核对
实时展示工具调用轨迹与耗时，回答自动区分「原文依据」与延伸分析，支持点击 `[N]` 引用编号跳转 PDF 原文核对。

![PaperDesk 流式 Agent 问答与溯源引用](docs/images/03-agent-chat.png)

### 4. 研究笔记（Tiptap v3）与 PDF 高亮素材联动
支持标准 GFM Markdown 与自定义 PDF 原文摘录卡片互转，右侧实时联动三色 PDF 高亮素材一键插入正文，顶部支持「AI 写作（保留摘录卡 + 可撤销）」与 `.md` 导出。

![PaperDesk Tiptap 研究笔记与高亮素材](docs/images/04-notebook.png)

### 5. 多源文献检索与常用学术网站
支持「关键词检索 / AI 检索」双模式、8 个开放学术数据源按需勾选并发检索、多维度排序与后台保活，同时聚合 22 个主流中外文学术平台支持带词跳转。

![PaperDesk 多源文献检索与常用学术网站](docs/images/05-search.png)

---

## 系统架构

![PaperDesk 系统架构](docs/images/architecture.svg)

完整模块边界、Agent 工具规范、SSE 事件协议与下载冷却状态机见 **[docs/architecture.md](docs/architecture.md)**。

---

## 工程实践与架构决策

以下为项目开发过程中解决的主要工程问题，详细根因分析、代码路径与评测数据见 **[docs/engineering.md](docs/engineering.md)**：

| 领域 | 核心问题 | 解决方式 |
| --- | --- | --- |
| **Agent 架构** | 旧版前置规则分类易拒答通用问题，重型编排框架增加流式控制复杂度 | 收敛为原生 Function-Calling ReAct 循环（`stream_agent.py`），统一 SSE 协议与 10 个工具 |
| **多模型适配** | 混合推理模型（GLM / Qwen3 / R1）思考链耗尽 `max_tokens` 致空回复；多网关扩展参数报 400 | 按任务分级控制预算（长文写作 `>= 8192`）+ 网关思考开关自动映射与会话级缓存 + `ModelAccessError` 分类提示 |
| **写工具安全** | Agent 改写笔记易盲改覆盖、破坏 `:::quote` 摘录卡、无法回滚 | 读-写分离 + `replace_section` 局部替换 + `[[QUOTE_CARD_N]]` 占位符保护 + 改前快照撤销 + 跨视图版本戳同步 |
| **跨语言检索** | 中文问英文论文词面重合度低；远端 Embedding / Reranker 异常影响问答 | 通用中英科研术语降权扩展 BM25 + 倒排缓存 + BGE-M3 + RRF + Reranker；远端故障自动回退本地 BM25 |
| **加载性能** | PDF 首屏打开耗时数十秒；文献库切页反复全量重拉 | `0ms` 并行拉流 + `lite/fast` 接口拆分 + `IntersectionObserver` 视口懒渲染；列表跳过 Chroma 全表扫描并加 TanStack Query 缓存 |
| **流式一致性** | 问答中途切标签或新建对话导致已生成输出丢失 | 前端 `LiveRun` 多后台流池 + 组件保活；后端首包建会话 + `finally` 断流落盘 |
| **编辑器排障** | ProseMirror 受控回灌打断中文 IME；并发保存乱序；右向左拖选断开与 Windows 光标不可见 | `lastEmittedMarkdownRef` + `externalSyncKey` 切断回灌；单调保存序号 + 创建期串行锁；动态对称 Padding 与自定义 SVG 光标 |

---

## 技术栈

| 层级 | 技术选型 | 说明 |
| --- | --- | --- |
| **后端服务** | Python 3.11+ · FastAPI · Uvicorn · Typer | 同端口托管 `/api` 与 `web/dist`；本机回环同源防护 + 可选公网登录守卫 |
| **Agent 与 RAG** | OpenAI / Anthropic SDK · ChromaDB · 倒排缓存双语 BM25 + RRF | 原生 Tool-Use 流式循环、结构化错误分类、五阶段检索 Trace |
| **文档解析与数据源** | PyMuPDF (`fitz`) · `httpx` · `python-docx` | 双栏阅读序、完整表格切分、`bbox` 坐标定位、8 源异步并发适配器 |
| **前端工作台** | React 19 · TypeScript 6 · Vite 8 · Tailwind CSS v4 | TanStack Query v5 · PDF.js v6 · Tiptap v3 · KaTeX · Lucide |
| **测试与 CI** | `pytest`（182 passed）· `oxlint` · `tsc -b` · GitHub Actions | Python 3.11 / 3.13 矩阵测试 + Node 22 前端 lint 与构建检查 |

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
│   ├── agent/stream_agent.py     # 流式 Function-Calling ReAct Agent 内核
│   ├── rag/                      # 混合检索（hybrid / embedder / reranker / splitter / vectorstore / tracing）
│   ├── parsing/                  # PyMuPDF 双栏/表格 PDF 解析与 DOCX 解析
│   ├── sources/                  # 8 个开放学术数据源适配器（OpenAlex / S2 / Crossref / DBLP / arXiv / HF / EPMC / CORE）
│   ├── services/                 # 多源检索、下载冷却策略、快速入库、跨篇对比、AI 写作与导出
│   ├── server/                   # FastAPI 工厂、6 组核心路由、同源/登录守卫、后台任务执行器
│   ├── cli/                      # CLI 入口（pa serve / pa version）
│   └── llm.py / library.py / projects.py / chatstore.py
├── web/src/v4/                   # 前端工作台核心（23 个 TS/TSX 模块；web/src 共 29 个）
│   ├── pages/                    # LibraryView / ChatView / NotebookView / SearchView / SettingsView
│   ├── components/               # PdfReaderView / PdfFetchModal / NotebookEditor / Chat*Card / ConfirmDialog
│   └── api.ts / notebookMarkdown.ts / academicPortals.ts / paperLinks.ts
├── tests/                        # 182 项通过的自动化测试（路由、Agent、混合检索、解析、下载策略、源解析）
├── docs/                         # 架构设计、工程实践与界面预览
└── .github/workflows/ci.yml      # Python 3.11/3.13 + Node 22 双通道 CI
```

---

## 边界说明

- **本地存储与数据隔离**：运行数据（`data/library.db`、`data/db/`、PDF 原文与 `data/settings.json`）均保存于本地 `data/` 目录且排除在 Git 之外，不会向第三方同步文献库内容。
- **错误处理边界**：对话模型欠费、失效或不支持工具调用时抛出结构化 `ModelAccessError` 引导切换，不静默替换其他模型；远程 Embedding / Reranker 不可用时自动回退本地 BM25 并在检索 trace 中记录原因。
- **合规获取全文**：PDF 自动获取仅访问开放获取（OA）链接与开放仓储，遇到机构订阅墙或人机验证时记录状态并引导通过官方原文链接手动上传，不绕过付费墙或反爬验证。

---

## 延伸文档

- [系统架构与协议设计（docs/architecture.md）](docs/architecture.md)
- [工程实践与架构决策记录（docs/engineering.md）](docs/engineering.md)
- [领域词汇表（CONTEXT.md）](CONTEXT.md)
- [贡献指南与开发规范（CONTRIBUTING.md）](CONTRIBUTING.md)

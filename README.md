# Paper Research Agent · 个人科研文献阅读助手

面向科研文献调研的本地优先智能体工作台，打通**多源论文发现 → 全文解析与版本化索引 → 可溯源问答 → 跨论文实验条件对照 → 可控多步 Agent 执行**，提供 Web、CLI 与 MCP 三种入口。

[![CI](https://github.com/yycf1/paper-research-agent/actions/workflows/ci.yml/badge.svg)](https://github.com/yycf1/paper-research-agent/actions/workflows/ci.yml)
![Python](https://img.shields.io/badge/Python-3.11%2B-3776AB)
![React](https://img.shields.io/badge/React-19-149ECA)
![TypeScript](https://img.shields.io/badge/TypeScript-6-3178C6)

[快速开始](#快速开始) · [核心架构](#架构与工程设计) · [评测与验证](#评测与验证) · [离线体验](#无需密钥的离线体验) · [文档导航](#文档导航)

---

## 核心特性与工程亮点

| 模块 | 核心设计 |
| --- | --- |
| **混合检索与诊断** | BGE-M3 向量召回 + BM25 词项召回 + 笔记召回，经 RRF 融合与 BGE Reranker 重排；记录各阶段候选与降级信息，支持逐阶段定位证据遗漏 |
| **可溯源问答与核验** | 显式论文范围控制（全库或 1–6 篇子集），证据不足时拒答；答案引用绑定原文片段及 PDF 页码，引用编号异常时自动有界修复，并支持 Claim 级独立核验与页码文本层校验 |
| **跨论文实验条件对照** | 抽取研究目标、数据集、评价指标与评估协议，保留原始值、规范化值及带 SHA256 版本和字符区间的原文摘录；解耦引用定位（`citation_status`）与语义支持（`support_status`），显式标出实验口径差异与缺项，避免按裸值盲目排名 |
| **可控 Agent 运行时** | 原生 Function Calling 循环 + 强制硬护栏：步数与 Token 预算双闸软着陆、签名级+工具级双层防重复循环、保配对关系的滑动窗口上下文压缩、`PaperScope` 作用域锚定防任务漂移，以及统一调用台账（`CallLedger`）与任务后独立验收 |
| **多源发现与生命周期** | 接入 OpenAlex / Europe PMC / arXiv，预览筛选入库、跨源去重、多开放副本回退下载与 PDF 完整性校验；批量下载有界并发（`download_workers`）+ 失败原因落账与指数冷却，自动获取无望（无开放副本/来源拒绝）的论文判定「需手动补充」并引导从来源页下载后上传（含题录弱匹配警告）；单篇状态机统一收口于 `services/lifecycle.py`，支持内容/配置版本指纹检查、断点续跑与 Chroma 写入失败回滚 |
| **Web / CLI / MCP 复用** | 三端共享同一 `TOOL_REGISTRY` 与 `ToolExecutor`；Web 端通过 SSE 推送步骤事件与 `threading.Event` 挂起实现 HITL 确认，MCP 端实现 `InputRequiredResult` / `elicitation/create` 确认门与 `request_state` 归属校验 |

---

## 界面预览

本机启动后在文献库点击 **体验只读示例**（或直接访问 `/?demo=research`），即可使用内置合成资料体验**带原文页码核对的问答**、**跨论文实验条件差异核对**与**证据不足拒答**，无需配置模型密钥。

![只读示例中的跨论文条件核对](docs/images/research-demo-preview.png)

![电脑端文献工作区](docs/images/workspace-library-desktop.png)

*文献库与在线发现分离，支持分组、筛选、勾选论文进入定向问答或跨论文比较。*

![独立阅读工作区](docs/images/workspace-reader-desktop.png)

*独立阅读页集中展示索引就绪状态、精读报告、字段级原文依据与针对本文的追问。*

![明确论文范围的比较](docs/images/workspace-comparison-desktop.png)

*勾选多篇论文横向对照实验条件与字段依据，显式提示数据集、划分与评估协议差异。*

![Agent 任务与左侧历史](docs/images/workspace-agent-history-desktop.png)

*问答与多步 Agent 任务分离；左侧常驻任务历史，支持 SSE 实时步骤流与人工确认门。*

---

## 架构与工程设计

```mermaid
flowchart LR
    U[Web / CLI / MCP] --> S[共享服务与 ToolExecutor]
    S --> AG[Function Calling Agent 循环<br/>硬护栏 · 滑动窗口 · 作用域锚定]
    S --> L[SQLite 文献与会话账本]
    S --> P[LangGraph 处理流水线<br/>下载 · 解析 · 抽取 · 报告 · 索引]
    P --> V[Chroma 向量与文档库]
    S --> Q[查询改写]
    Q --> D[BGE-M3 向量召回]
    Q --> B[BM25 词项召回]
    V --> D
    V --> B
    D --> F[RRF 融合 / Reranker 与降级]
    B --> F
    F --> A[可溯源问答与独立核验]
    S --> E[字段证据绑定 / 版本校验 / 人工复核]
    S --> T[SSE 事件流 / JSONL 轨迹 / CallLedger]
```

- **后端**：Python 3.11+、FastAPI、Pydantic、SQLite、Chroma、PyMuPDF、python-docx
- **智能体与协议**：自定义 Function Calling 运行时循环；LangGraph 编排文献批处理流水线；MCP Server（stdio）复用统一工具注册表与 HITL 确认机制
- **检索与证据**：BGE-M3 + BM25 + RRF + BGE Reranker，支持降级回退与逐阶段诊断 trace
- **前端**：React 19、TypeScript、Vite、SSE

详细模块职责与数据流说明见 [架构说明](docs/architecture.md)。Python 包名 `paper_agent`、分发名 `paper-agent` 与 CLI 命令 `pa` 保持兼容。

---

## 快速开始

环境要求：Python 3.11+、Git、`uv`（仓库包含预构建前端产物，仅启动服务无需 Node.js；二次开发前端需 Node.js 20.19+ 或 22.12+）。

```bash
git clone https://github.com/yycf1/paper-research-agent.git
cd paper-research-agent
uv sync --locked
```

复制 `.env.example` 为 `.env` 并填写模型 API Key（Windows PowerShell 使用 `Copy-Item .env.example .env`，macOS/Linux 使用 `cp .env.example .env`）：

```dotenv
LLM_API_KEY=your_api_key_here
```

默认 `config.yaml` 配置了 DeepSeek-V3.2 对话模型、BGE-M3 嵌入模型与 BGE Reranker，均走 OpenAI 兼容端点并使用 `LLM_API_KEY`（可在 `config.yaml` 分别切换服务商，或在 Web 设置中覆盖对话模型与 Anthropic Messages 协议）。启动服务本身不触发模型调用：

```bash
uv run pa serve --host 127.0.0.1 --port 8000 --no-login
```

打开 <http://127.0.0.1:8000> 进入工作台（API 文档位于 <http://127.0.0.1:8000/docs>）。本地运行数据默认保存在 `.gitignore` 忽略的 `data/` 目录中。Windows 下也可直接运行 `powershell -ExecutionPolicy Bypass -File .\启动演示.ps1`。面向远程或反向代理部署时请移除 `--no-login` 以启用内置登录守卫。详见 [使用指南](docs/usage.md)。

---

## 无需密钥的离线体验

1. **Web 只读示例**：启动服务后访问 `http://127.0.0.1:8000/?demo=research`，可直接体验带页码的原文核对与跨论文条件比较。
2. **CLI 离线证据诊断**：使用随仓库提供的合成语料运行 BM25 证据诊断与版本校验，无需调用任何外部 API：

```bash
uv run pa eval-evidence \
  --dataset examples/offline-evidence/cases.json \
  --snapshot examples/offline-evidence/corpus.json \
  --mode bm25 --k 2 \
  --output data/evidence-eval/offline-demo.json
```

---

## 评测与验证

### 1. 检索组件消融（开发集对照）

在本地 1,093 个索引片段、25 道带章节标注的按篇限定检索题（[eval/evalset.json](eval/evalset.json)）上，使用 `scripts/benchmark_retrieval.py` 实测各检索策略对照（原始数据见 [docs/retrieval_benchmark.json](docs/retrieval_benchmark.json)）：

| 策略 | Hit@1 | Hit@3 | Hit@5 | Hit@8 | MRR | nDCG@8 |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| 纯向量（BGE-M3） | 0.52 | 0.80 | 0.92 | 1.00 | 0.679 | 0.733 |
| 纯 BM25 | 0.12 | 0.24 | 0.32 | 0.40 | 0.202 | 0.250 |
| 混合召回（RRF） | 0.40 | 0.76 | 0.92 | 0.96 | 0.590 | 0.671 |
| **混合 + 重排（BGE Reranker）** | **0.60** | **0.84** | **0.92** | 0.92 | **0.733** | **0.765** |

> **观察与取舍**：混合 + 重排显著提升了靠前排序质量（Hit@1 `0.52 → 0.60`、MRR `0.679 → 0.733`、nDCG@8 `0.733 → 0.765`），但在中英跨语言提问场景下纯 BM25 词项重合度偏低，RRF 阶段引入了部分噪声并使 Hit@8 从 1.00 略降至 0.92。可通过 `uv run python scripts/benchmark_retrieval.py` 在自有语料上复现上述消融。

### 2. 自动化测试与质量保障

- **后端回归测试**：涵盖解析覆盖、内容/配置版本校验、向量库并发初始化与写入回滚、检索作用域、引用结构校验与修复、字段证据绑定、Agent 护栏与独立验收、MCP 确认门及 Web API 认证/任务流。
- **持续集成**：GitHub Actions 在 Linux 环境下矩阵运行 Python 3.11 / 3.13 `pytest`、CLI 冒烟、离线证据诊断以及 Node 22 前端 `lint` 与生产构建（状态见顶部 CI 徽章）。
- **详细验证与边界说明**：见 [验证记录](docs/validation.md) 与 [研究助手改造对比](docs/research-assistant-validation.md)。

### 3. 已知边界

- **引用与语义分离**：引用定位正确仅证明片段归属与逐字摘录一致，语义支持仍需结合原文复核；自动字段匹配默认保持 `unverified`，未确认实验口径时不按裸值排名。
- **长文与扫描页**：长文结构抽取与报告默认采用有预算的分段窗口并显式记录覆盖/遗漏范围（详见 [文献覆盖说明](docs/document-coverage.md)）；默认关闭独立 OCR 服务，复杂跨页表格还原尚在持续改进。
- **检索规模与执行隔离**：当前 BM25 面向个人库规模在内存实时计分，未针对超大规模语料建立持久化倒排索引；复现代码执行使用工作区白名单与本机子进程超时限制，暂未接入容器级隔离，请仅在确认可信代码后放行。

---

## 本地开发

```bash
# 后端测试
uv sync --locked --dev
uv run pytest -q
uv run pa --help

# 前端检查与构建
cd web
npm ci
npm run lint
npm run build
```

## 文档导航

| 文档 | 说明 |
| --- | --- |
| [架构说明](docs/architecture.md) | 模块职责、生命周期状态机、Agent 护栏、RAG 与字段绑定数据流 |
| [使用指南](docs/usage.md) | 安装、模型配置、Web / CLI / MCP 用法与常见问题 |
| [五分钟演示](docs/demo.md) | 免 Key 演示路径、完整研究流程与设计取舍 |
| [任务验收与调用观测](docs/agent-outcomes-and-usage.md) | 验收条件契约、CallLedger 用量观测与轨迹回读 |
| [证据级评测说明](docs/evidence-evaluation.md) | 逐阶段候选诊断、失败分类与人工复核机制 |
| [字段证据绑定说明](docs/field-evidence.md) | 引用定位与语义支持解耦、版本校验与人工复核格式 |
| [验证记录](docs/validation.md) | 自动化测试、检索消融、下载可靠性与已知限制汇总 |
| [工程踩坑记录](docs/lessons.md) | 外部数据源降级、解析边界与 Agent 工程实践总结 |

欢迎通过 Issue 反馈问题，提交前请参考 [贡献说明](CONTRIBUTING.md)。

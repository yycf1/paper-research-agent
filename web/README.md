# Paper Research Agent Web

个人文献库智能体的 React + TypeScript 前端。包含文献库、论文详情、对话、Agent 任务、字段证据表和本地模型设置。

## 本地开发

要求 Node.js 20.19+ 或 22.12+。先在项目根目录运行 `uv run pa serve`，然后：

```bash
cd web
npm ci
npm run dev
```

Vite 默认监听 5173，`/api` 代理到 `http://127.0.0.1:8000`，可在 `vite.config.ts` 修改。

```bash
npm run build
npm run lint
```

构建结果写入 `web/dist/`，由 FastAPI 同端口托管。仓库保留构建产物；发布前端改动时同步构建。既有 React lint 警告在[验证记录](../docs/validation.md)中说明。

## 代码入口

| 路径 | 职责 |
| --- | --- |
| `src/App.tsx` | 根组件（重导出 Gate → Workspace） |
| `src/Gate.tsx` | 登录门禁：未认证前业务组件不挂载，避免首屏 401 打回 |
| `src/Workspace.tsx` | 页面切换（query 路由 + 常驻挂载）、深链和跨页信号（待执行任务 / 研究范围） |
| `src/pages/Library.tsx` | 文献库/发现页容器：列表、批量操作、上传与删除 |
| `src/pages/library/useLibraryData.ts` | 库列表数据层：筛选、请求、竞态防护与防抖 |
| `src/pages/library/SearchPanel.tsx` | 发现页检索表单（来源、高级筛选、示例方向） |
| `src/pages/library/SearchResultsDialog.tsx` | 检索候选预览与入库 |
| `src/pages/library/GroupChips.tsx` | 分组筛选条与分组管理（新建/重命名/删除） |
| `src/components/PaperDetail.tsx` | 文献处理、报告、字段依据与复现产物 |
| `src/pages/Assistant.tsx` | 会话、Agent 任务、SSE 与轮询回退 |
| `src/components/FieldEvidence.tsx` | 三字段比较、待核对状态与原文展开 |
| `src/components/Modal.tsx` | 通用文本输入/确认对话框（替代原生 prompt/confirm） |
| `src/components/ErrorBoundary.tsx` | 渲染异常兜底，不白屏 |
| `src/api.ts` | 后端类型与请求封装 |

自动匹配到的原文是候选依据，页面中的“待核对”不代表事实得到支持。更多说明见[项目首页](../README.md)。

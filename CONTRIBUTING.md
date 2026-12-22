# 贡献与问题反馈

提交 Issue 或 PR 前，建议先阅读 [README](README.md)、[系统架构](docs/architecture.md)、[工程实践与架构决策](docs/engineering.md) 与 [领域词汇表](CONTEXT.md)。

提交问题时请附带：复现步骤、Python / Node / 操作系统版本、预期与实际行为以及脱敏后的日志。**请勿附带 API Key、`.env`、`data/settings.json`、本地数据库或无权公开的文献全文。**

## 本地开发与验证

```bash
# 后端依赖安装、测试与 CLI 检查
uv sync --locked --dev
uv run pytest -q
uv run pa --help
```

前端改动需同步执行静态检查与构建，并确保 `web/dist` 与源码一致：

```bash
cd web
npm ci
npm run lint
npm run build
```

## 工程约定

- 自动化测试全部基于离线夹具与 Mock 模型，常规 CI 不调用收费外部模型。
- 修改检索链路时保留五阶段 `trace` 与自动降级逻辑；修改 Agent 写操作工具时保留读前校验、占位符保护与撤销快照。
- 保持简洁、克制的学术工具风格，不随意引入重型框架或破坏 `data/` 目录的数据隔离边界。

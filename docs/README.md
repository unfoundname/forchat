# ForChat 文档

从你现在要做的事进入对应指南。通用术语和层级定义见 [CONTEXT.md](../CONTEXT.md)。

## 安装和运行

- 安装引擎、跑离线示例或配置真实模型。 [快速开始](../README.md#安装) · [最小工作流](workflows/minimal.md)
- 启动、打包和分发 ForChat 桌面端。 [桌面分发与首次启动](desktop.md)
- 安装、启停 workflow，并查看运行记录。 [Workflow 注册表](workflow-registry.md) · [HTTP API](api.md)
- 接入触发源或在 ForChat 项目的拓扑图中查看运行事件。 [触发器与插件](triggers.md)

## 编写、验收和交付 workflow

- 创建或修改 workflow，并运行单 worker 和整包验证。 [Workflow 编写](workflow-authoring.md) · [Workflow 包契约](workflow-package.md)
- 定义 worker 的输入、产物、能力范围和独立评测。 [Worker 设计](worker-design.md) · [评测案例格式](../examples/worker-evals/README.md)
- 提交多个项目，固定验收参数，并用匹配回执放行整合。 [批量项目交付](../examples/workflows/project-delivery/README.md) · [前端交付示例](../examples/workflows/frontend-reconstruction/README.md)
- 设计无人值守的验收、发布和仓库卫生检查。 [自动交付闭环](autonomous-delivery.md) · [Workflow 仓库卫生](workflow-hygiene.md)
- 从已有会话提炼可复用的工作流。 [Session → Workflow](session-to-workflow.md)

## 开发和维护 ForChat

- 对齐原语、workflow 定义和运行实例，了解宿主和运行时的分工。 [领域词汇](../CONTEXT.md) · [架构](architecture.md)
- 查阅原语现状、缺口和性能测量口径。 [原语能力与缺口](primitives-gap.md) · [性能基线](performance.md)
- 接入插件、MCP 和技能。 [插件运行时](plugin-runtime.md) · [扩展](extensions.md)
- 设置执行边界和资源限制。 [运行隔离](isolation.md) · [部署沙箱](sandbox.md) · [Windows 写隔离](sandbox-windows.md) · [分布式执行](distributed.md)
- 修改 ForChat 前端或准备提交。 [前端准则](ui-principles.md) · [贡献指南](../CONTRIBUTING.md) · [安全策略](../SECURITY.md)

## 案例和项目记录

- 查看浏览器 ZIP 工作台和 Windows 原生版的实测结果、发布证据与归档入口。 [ZIP 工作台案例](benchmarks/zip-workbench.md)
- 查看专项任务的范围和验收标准。 [B 站核心站](benchmarks/bilibili-core.md) · [DCASE Task 2](benchmarks/dcase2026-task2.md)
- 查阅产品规划和演进历史。 [产品路线图](roadmap.md) · [早期架构决定](decisions/0001-layering.md) · [早期发布记录](release.md)

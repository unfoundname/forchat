# 架构

## 分层

```text
apps/desktop + ../front/workbench
  Electron 窗口 + 独立构建的 React 办公桌
        ↓ HTTP / SSE
forchat/server*.py
  HTTP 路由、运行管理、会话、设置、插件、触发器
        ↓
forchat/workflows                 forchat/tools, providers, skills
  工作流定义、组装、交付和独验       工具、模型与技能实现
        ↓
forchat/primitives
  worker / event / scheduler / contracts / replay / 文件指纹
        ↓
forchat/exec, subproc
  唯一进程出口、超时、脱敏、隔离
```

原语层独立提供执行循环、事件回放、上下文管理、预算和文件核对。运行时由 [工作流入口](../forchat/workflows/runtime.py) 装配。[WorkflowBehavior](../forchat/workflows/policy.py) 在调用执行循环时提供重试、任务汇合和上下文恢复行为。新代码从 `forchat.workflows` 导入 `Runtime`、`WorkflowDef`、`WorkerTemplate` 和 `WorkflowError`。原示例的公开导入名由应用入口按需解析。

[检查范围](../forchat/workflows/check_binding.py)和[预检](../forchat/workflows/integration_precheck.py)归工作流管理。项目命令、包管理器、构建复用、验包、README 发布规则集中在 [delivery](../forchat/workflows/delivery)。README 可继续作为[项目记忆入口](../forchat/project_memory_docs.py)。[独验](../forchat/workflows/review.py)按模板的 `required_review` 验证委派结果、新旧提交及证据。原语保留用于历史回放的字段，不决定谁能签发。

[分层测试](../tests/test_layering.py)检查单向引用，并用独立解释器验证加载原语和执行循环时不会载入工作流或 Node 检查入口。

## Worker 执行

`PluginRuntime` 按服务名与插件 ID 发布绑定，`provider_selection` 在运行创建时解析全局与模板设置。独立进程通过双向 JSON 通道创建实例。每个实例有独立的初始化锁和释放点，连接级锁只保护实例索引。

`primitives/runtime_worker.py` 保留唯一的宿主驱动与流式解析。控制器通过 `agent_loop` 选择下一动作。`primitives/agent_scope.py` 管理每次启动的模型会话、控制器和工具管线实例。`primitives/runtime_tool_pipeline.py` 按顺序调用插件，并把模型提出的操作与插件直接发起的操作统一交给 `workflows/runtime_tools.py` 核验和执行。`workflows/runtime_lifecycle.py` 根据实际报告、验收要求和停止原因收尾。

`worker_services_bound` 和 `worker_services_released` 按实例、交付轮次和作用域 ID 配对。拓扑详情读取归档事件。协议、继承和取消语义见[插件运行时](plugin-runtime.md#执行循环与工具管线)。

## 数据归属

后端是唯一业务数据源。会话保存草稿、原始附件、消息和提交意图，项目保存需求、工作流版本、运行队列与验收关系，运行目录保存事件、快照和证据。服务器根据这些记录生成工作台视图。前端只缓存当前窗口的视图、编辑中的输入和在途请求，浏览器持久化只接受受约束的显示偏好。

发送草稿时，服务端在一次写入里转移原附件引用、保存消息和待处理意图并清空该版草稿。请求 ID 保证重试不重复入库。服务启动时继续读取待处理意图和项目队列。新消息不会改变已经提交的来源轮次。

## 一次运行

```text
桌面 / API / CLI
→ 加载 workflow 定义与本次运行输入
→ RunManager 检查准入并保存 workflow 快照
→ Runtime 装配工作区、工具、预算与执行边界
→ worker 实例执行 spawn / wait_workers / report
→ 事件流、worker 快照、工作区产物与验收证据
```

普通运行和带种子的运行共用 `Runtime`。批次的每个项目经 `RunManager.start_prepared` 分配独立运行，将种子复制到 `.runs/<id>/workspace`。运行结束后仍可打开工作区和证据。清理遵循运行保留策略。 [批量项目交付](../examples/workflows/project-delivery/README.md)

ForChat 桌面通过 HTTP/SSE 展示和控制运行，状态来自引擎。运行产物里的网页或 Windows 程序按其自身入口启动。 [桌面分发](desktop.md)

## 隔离

```text
Runtime worker thread
→ workspace scope
→ secret scope
→ IsolationPolicy contextvar
→ subproc.run
→ Windows ACL / AppContainer
```

Windows 上：

- `FORCHAT_SANDBOX=acl`：限制写；
- `network=none`：AppContainer 切断网络；
- 插件进程：AppContainer + manifest permission gate。

Linux/macOS 没有等价的文件系统/网络隔离，不能把同一套声明当成完整沙箱。

## Workflow 与插件

Workflow 包用配置、提示和检查约定描述可复用的分工与验收。

```text
examples/workflows/<name>/
  workflow.json
  prompts/
  checks/
```

插件是独立进程/包：

```text
examples/plugins/<name>/
  plugin.json
  plugin.py
```

市场只负责索引、安装、版本与权限展示；不要把所有 workflow/插件塞进主仓库。

## 相关文档

- 领域术语见 [CONTEXT.md](../CONTEXT.md)。
- 执行边界见 [隔离](isolation.md) 和 [插件运行时](plugin-runtime.md)。
- Worker 交付和发布验收见 [自动交付](autonomous-delivery.md)。

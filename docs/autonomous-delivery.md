# 自动交付闭环

本地项目交付已支持从冻结派发、构建和验收，到带哈希的发布清单。项目页可以把已验收的静态站点部署到自备 Linux 服务器，记录线上检查并在失败后回滚。其他部署方式可由相应项目的 workflow 声明。 [批量项目交付](../examples/workflows/project-delivery/README.md) · [静态站点部署](project-deployment.md)

## 一句话目标

> 一个项目版本由 workflow 协调设计、实现、测试、验收和部署。人提供目标，查看最终报告，并在需要时作发布决策。

这不是“让 agent 写代码”，而是：

```text
写代码
→ 自动编译
→ 自动测试
→ 自动页面验收
→ 自动部署
→ 自动 smoke
→ 自动生成交付报告
```

## 为什么必须做

重型项目编排的速度已经能到：

```text
半天出实现
```

如果验证仍然靠人工：

```text
每个页面看一遍
每个测试用例手点一遍
两三天才能确认
```

那么编排速度没有意义。

所以发布速度的瓶颈必须从“人测”变成：

```text
自动测试
自动视觉验收
自动部署验证
自动失败回修
```

## 异步无人值守

这是产品的核心差异点，不是附加功能。

用户启动 workflow 后可能：

```text
去开会
去处理别的事情
管理多条生产线
几个小时后才回来
```

如果 workflow 中途停下来等审批：

```text
用户 4 小时的任务窗口
→ 被一个审批弹窗卡住
→ 2 小时后才有人回复
→ 实际执行时间被浪费一半
```

这是不可接受的。

所以规则是：

- workflow 启动后必须能无人值守跑完；
- 不等待逐动作确认；
- 开工前确认必达行为、约束与验收。运行中 owner 依据这些条件决定常规实现和外观，已有输入的工作立即开始；
- 单一路径受阻时验证其他满足原要求的路径，同时推进独立切片。生产操作仍遵守已授权的隔离、备份和回滚条件；
- 经验证确实需要改变必达目标时，在最终报告保留原要求、证据、已完成部分及替代方案的代价。用户另行选定方案后再进入后续版本；本轮以原条件判定；
- 高风险能力在安装 workflow 时一次性声明/授权，运行期不再反复询问。

审批的替代不是“更大权限”，而是：

```text
预配置环境
+ 预授权能力包
+ 隔离执行
+ 自动 gate
+ 自动回滚
+ 完整审计
```

产品优势：

> 别人的 workflow 在等人；ForChat 的 workflow 在完成任务。


## 高风险处理原则

> 不要求用户审批高风险动作。高风险动作应该在 workflow 设计阶段被移出真实环境。

默认策略：

- 数据库：先复制/裁剪到专用小测试库，迁移、写入、回滚测试都在副本里做；
- 文件：使用 worktree、临时目录、文件副本，不直接改生产文件；
- 服务：先部署 staging，生产发布有备份、自动 gate、canary、smoke、回滚；
- 外部 API：优先 mock/staging，生产副作用由 workflow 预定义的受限凭据执行；
- 失败：自动回滚/清理，不让下一次运行继承脏状态。

审批不是安全边界。安全边界应该是：

```text
环境隔离
+ 最小权限
+ 自动 gate
+ 备份/回滚
+ 可审计证据
```


每次发布必须是一个可追踪的版本：

```text
workflow package
+ 代码 commit
+ 测试证据
+ 部署版本
+ smoke 结果
+ 回滚点
```

不能出现：

```text
代码改了
测试没跑
部署了
但没人知道部署的是哪个版本
```

## Agent 角色

同一个 workflow 中，可以由不同 worker/agent 承担角色：

| 角色 | 职责 |
|---|---|
| Planner | 把目标拆成发布范围和验收标准 |
| Architect | 设计接口、数据、目录和边界 |
| Builder | 后端/前端/脚本实现 |
| QA | 单元、集成、API、数据库、边界测试 |
| Browser QA | 浏览器 E2E、交互、响应式 |
| Visual QA | 截图、布局、组件、视觉回归 |
| Security | 权限、密钥、输入边界、依赖风险 |
| Deployer | staging、生产、配置、迁移 |
| Observer | 健康检查、日志、指标、smoke |
| Release Manager | 汇总证据、判断 gate、生成最终报告 |

角色可以由同一个 agent 或多个 worker 担任；关键是每个角色都要有**可验证输出**。

## 发布流水线

```text
目标/版本
  ↓
计划与验收标准
  ↓
实现
  ↓
编译 / lint / typecheck
  ↓
单元 + 集成 + API + DB 测试
  ↓
浏览器 E2E
  ↓
视觉验收
  ↓
安全与权限检查
  ↓
staging 部署
  ↓
staging smoke
  ↓
生产发布（自动 gate + 回滚点）
  ↓
生产 smoke + 指标观察
  ↓
最终报告
```

任一 gate 失败：

```text
收集失败证据
→ 定位到层
→ 在允许范围内修复
→ 重跑失败 gate 及受影响 gate
→ 最多重试 N 次
→ 仍失败则停止并报告
```

## 硬性 Gate

没有通过以下项目，不允许标记“可发布”：

```text
build
lint
typecheck
unit
integration
API contract
DB migration / schema
frontend build
browser E2E
visual acceptance
security checks
deploy smoke
```

不同项目可以增加 gate，但不能因为“人工看过”而跳过。

## 测试证据

每个 gate 都必须产出机器可读证据，而不是一句“已测试”。

建议：

```text
release-evidence/
  manifest.json
  test-results/
  e2e/
  screenshots/
  logs/
  deploy.json
  smoke.json
```

`manifest.json` 至少包含：

```json
{
  "version": "...",
  "commit": "...",
  "status": "passed",
  "checks": [
    {"name": "backend-tests", "status": "passed", "command": "..."},
    {"name": "browser-e2e", "status": "passed", "artifacts": ["..."]}
  ],
  "deployed_to": "...",
  "rollback": "..."
}
```

## 最终只给人看什么

默认只输出一份发布报告：

```text
版本
变更摘要
验收结果
部署地址
失败项
风险
回滚方式
需要人决定的事项
```

不默认展示：

- 每个 worker 的对话；
- 每个测试的完整 stdout；
- 每个页面的全部截图；
- 中间失败的噪声。

这些留在 artifact/日志里，需要时再展开。

## 与 ForChat 的映射

目前的本地交付按下面的顺序运行。

1. 协调 worker 用 `spawn_batch` 读取冻结派发计划。实现 worker 交付 `required_outputs` 声明的文件，构建 worker 可用 `command_scope` 执行固定参数的命令并交付可执行文件。
2. 验收 worker 用 `run_checks` 对最终候选执行已经冻结的检查。回执绑定检查脚本、参数、基准文件和候选文件。截图、哈希核对与业务结果由检查脚本写成证据。
3. 协调 worker 从报告获取当前有效回执。`required_check_receipt` 校验候选和声明一致后，整合 worker 才能开始。整合通过 `write_delivery_manifest` 生成 `delivery.json`，批次再独立核对整合报告、回执与文件。
4. 工作流可用 `send_worker` 将实际诊断交回实现 worker，修改后重新验收。批次也可以从冻结输入另起一次运行来重试项目。

浏览器页面和 Windows 可执行文件可以使用同一套交接约定，各自声明合适的检查脚本。生产目标、部署后观察和回滚条件仍取决于具体项目。 [Workflow 构建与修改](workflow-authoring.md) · [ZIP 工作台案例](benchmarks/zip-workbench.md)

## 不能自欺

发布系统必须明确区分：

```text
PASS
FAIL
SKIP
```

不能用 SKIP 冒充 PASS。

必须保留：

- 原始命令；
- 退出码；
- 截图/日志；
- 版本和 commit；
- 未覆盖项。

> 自动交付的目标不是“看起来自动化”，而是：失败会拦住，成功有证据，人能在一页内判断能不能发。

## 产品级验收

第一版完成标准：

```text
改一个小版本
→ 自动跑完门禁
→ 自动部署 staging
→ 自动 smoke
→ 生成一份发布报告
→ 人看完报告即可决定是否发布
```

第二版：

```text
失败自动回修
→ 重跑受影响 gate
→ 通过后自动发布生产
→ 生产 smoke 失败自动回滚
```

## 预算策略

预算是**上限**，不是目标，也不是平均值。

- 不用上一轮实际消耗去卡下一轮的下限；
- 重型 workflow 默认 `max_total_tokens = 1B`、`max_total_workers = 300`、墙钟 7 天；
- 单个 worker 默认 `100M tokens / 24h` 上限，实际跑到多少由任务决定；
- 截断验收造成的重跑成本，通常高于放宽上限；
- 保留约束靠 `max_rounds`、`max_steps`、并发和验收证据，而不是把总预算调到刚刚够。

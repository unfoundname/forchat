# ForChat 产品路线图

## 1. 产品定位

ForChat 的核心不是“聊天客户端”，也不是“通用 Agent 框架”。

一句话定位：

> **ForChat 是一个以重型项目编排能力为核心、以精选 workflow 市场为入口的个人自动化工作台。**

三个层次：

```text
执行引擎
  重型项目编排、worker、事件、预算、产物、检查
        ↓
Workflow
  用户安装的、经过精选和验收的完整工作流
        ↓
触发器 / 插件
  把浏览器、手机、服务器、定时任务里的消息接进 workflow
```

用户不需要自己设计 agent 拓扑。  
用户从市场里找到**效果已经被验证过**的 workflow，安装、配置、接上触发源，然后日常使用。

“重型项目编排”是底层优势；  
“精选 workflow 市场 + 个人自动化”是产品形态。

两者不是两个产品，而是同一套引擎的两层：

```text
重编排能力
  → 被封装成高质量 workflow
  → 通过插件/触发器进入用户日常
```

## 2. 产品原则

1. **核心只提供原语**
   - Runtime、事件、触发、插件、artifact、预算；
   - 不把 OCR、角色卡、素材库等业务逻辑硬塞进核心。

2. **官方 workflow 与核心分离**
   - 官方可以精挑细选、持续维护推荐 workflow；
   - 但 workflow 是独立包，不进入 `forchat` 核心。

3. **用户安装 workflow，不手搭 agent**
   - 不做拖拽画布；
   - 不做让普通用户手写拓扑；
   - 配置以表单、参数、触发源为主。

4. **workflow 必须有可验收结果**
   - 每个官方 workflow 都有输入、输出、验收标准；
   - 不是“看起来跑过”，而是有 artifact、报告、检查或截图。

5. **并发是产品能力**
   - 多个 workflow 同时运行；
   - 有资源配额、优先级、暂停/取消；
   - UI 清楚展示每个运行的状态和产物。

6. **插件可扩展，但不能默认信任**
   - manifest、权限、token、安装确认；
   - 第三方插件默认不可信；
   - 需要沙箱/隔离后再谈插件市场。

## 3. 当前基线

已经具备：

- Runtime / worker / spawn / report / budget；
- 事件日志、重放、恢复；
- Session / Planner / brief / run；
- 触发器、小宠物收件箱、插件 manifest、SDK；
- 浏览器扩展参考实现和 server ingest；
- SQLite WAL、公平调度、背压；
- 进程内 worker mailbox、`send_worker`；
- 启动约 3ms，真实 DeepSeek 首 token 秒级；
- `tests/run_all.py`、ruff、layering 通过。

还缺：

- Workflow 包契约；
- Workflow 目录和市场；
- 安装/配置/运行 workflow 的 UI；
- 桌面分发和首次启动；
- 插件权限/沙箱；
- 多 workflow 并发调度和资源隔离；
- 真实模型并发验收；
- 发布、版本和升级。

## 4. 路线图

### P0：先让用户“安装并跑起来一个 workflow”

#### P0-01 Workflow 包契约

定义：

```text
workflow.json         执行拓扑
workflow.package.json元数据
inputs / outputs
triggers
permissions
version
checks
```

验收：

- 一个目录可以被注册、校验、安装；
- 版本、输入输出、触发类型有明确 schema；
- 非法包在加载期失败，不静默忽略。

#### P0-02 Workflow 注册表

新增 workflow registry：

```text
GET  /workflows
GET  /workflows/<id>
POST /workflows/install
POST /workflows/<id>/enable
GET  /workflows/<id>/runs
```

验收：

- 安装、启用、禁用、版本选择；
- 与现有 `RunManager` 对接；
- 不破坏 `examples/workflows` 的 CLI 使用。

#### P0-03 Workflow 市场页面

第一个市场 UI：

- 列表 / 分类 / 搜索；
- 详情；
- 安装；
- 配置输入；
- 绑定触发源；
- 运行；
- 运行历史和产物。

验收：

- 用户可以完全不碰终端；
- 从市场安装一个 workflow 并运行成功；
- 失败时有可读错误和日志。

#### P0-04 一个官方参考 workflow

第一个官方推荐 workflow：

- 有清晰输入输出；
- 有验收脚本；
- 有示例输入；
- 有成功/失败报告；
- 最好覆盖一个真实日常场景。

不建议一开始就做很大的 workflow；先做可验收的小工作流。

#### P0-05 桌面分发与首次启动

- Electron 安装包；
- Python sidecar 打包；
- API key 设置与校验；
- 首次启动向导；
- 错误诊断（key / 网络 / 插件 / workflow）；
- 日志导出。

验收：

- 新机器安装后无需开发环境即可运行；
- 首次配置能在 UI 内完成；
- 出错时能定位到层。

### P1：让 workflow 进入日常

#### P1-01 多 workflow 并发

首版已完成：

- 全局并发上限与 per-workflow 上限；
- 排队与优先级字段；
- 排队和运行中任务的暂停/恢复/取消；
- 运行队列页面，多个运行同时可见；
- 运行默认配置：`FORCHAT_MAX_ACTIVE_RUNS=100`、`FORCHAT_MAX_RUNS_PER_WORKFLOW=100`；
- 全局 worker 配额：`FORCHAT_MAX_TOTAL_WORKERS=100`（跨 run 共享）。

待补：

- token / 内存 / 磁盘资源配额；
- priority 的前端入口和更细的调度策略。

#### P1-02 插件权限与隔离

- 每个插件独立 token；
- manifest 权限强制；
- 子进程沙箱；
- 安装确认；
- 插件卸载/升级；
- 插件日志。

验收：

- 不可信插件无法读任意文件/发任意网络请求；
- 用户可以看见插件申请了哪些权限；
- 插件崩溃不影响主进程。

#### P1-03 触发源产品化

- 浏览器扩展安装/配对；
- 手机/IM 接入；
- 触发源配置 UI；
- 触发规则；
- 失败重试和死信。

验收：

- 用户可以从浏览器/手机发送一条消息；
- 小宠物收件箱收到；
- 可手动确认或自动执行 workflow。

#### P1-04 可观测性

- 每个 workflow 的运行时间线；
- worker 状态；
- artifact 浏览；
- 失败原因分类；
- 触发器积压；
- 延迟/队列深度指标。

#### P1-05 真实模型验收

- 真实 DeepSeek 并发；
- 工具调用；
- 中断/重连；
- 长上下文；
- 多 worker 同时运行。

#### P1-06 自动交付闭环

目标：一个小版本的实现、测试、页面验收、部署 smoke 和发布报告全部由 agent 完成。

关键交付：

- release package 契约；
- build/lint/type/unit/integration/E2E/visual 测试矩阵；
- release gate；
- 失败证据驱动的自动回修；
- staging → production 部署与回滚；
- 一份可判断“能不能发”的最终报告；
- 运行期无人值守，不等待人工审批；遇到风险走隔离/回退，并把判断项放进报告。

详细约定：[autonomous-delivery.md](autonomous-delivery.md)

#### P1-07 Workflow Authoring

目标：既能构建全新 workflow，也能对已有 workflow 做细粒度修改。

关键交付：

- Patch：只改目标 prompt / worker / hook / check；
- Build：从目标生成完整 workflow 包；
- Repair：从失败证据回修 workflow；
- 自动校验、FakeProvider smoke、版本递增、diff 和证据；
- 运行时编排画布保持只读，编辑走独立 Authoring 面。

详细约定：[workflow-authoring.md](workflow-authoring.md)

#### P1-08 Session → Workflow

目标：把一次成功长会话提炼成可重复 workflow，而不是让用户下次重新聊一遍。

关键交付：

- 导入 ForChat / Cursor / Claude Code / git / 测试记录；
- 提取目标、决策、动作、验收、输入变量；
- 生成 workflow 包和 checks；
- 先达到 60 分，再通过 Patch/Repair 迭代；
- 本地脱敏，不把敏感会话带入市场。

详细约定：[session-to-workflow.md](session-to-workflow.md)

## 里程碑：B 站核心站 benchmark

不是当前马上执行；在编排、验收、合并和交付闭环足够稳定后启动。

范围：20–30 个核心页面、视频播放、上传、OSS、转码、自动审核、评论、弹幕、点赞/投币/收藏/转发、空间、搜索、分区、简易推荐、真实 API/DB、部署和自动验收。

用户只提供 OSS、服务器、域名；转码工具、素材、依赖和配置由 agent 自行解决并记录证据。

明确不含：活动、直播、会员支付、广告、真实推荐算法、移动端和隐藏业务；完整人工审核团队不做，但自动审核和审核状态流转必须做。

详细约定：[benchmark-bilibili-core.md](benchmark-bilibili-core.md)

## 里程碑：Git 分发

Workflow 和插件逐步拆成独立仓库，通过 Git URL 安装、锁版本、更新和回滚；主仓库只保留核心、契约和极小示例。

详细约定：[git-marketplace.md](git-marketplace.md)

#### P1-09 Worker Authoring 与页面审查

目标：Worker 不是 prompt 模板，而是角色 + 工具 + 技能 + 输出契约 + 验收器的复合体。

关键交付：

- 统一 WorkerTemplate/catalog 的编辑和版本记录；
- EvalFixture / EvalResult / Evaluation（叶子独立评测已接入，团队评测待补）；
- PageSnapshot；
- ElementGraph / Affordance；
- VisualGrounding / ElementMatch；
- ReviewReport；
- 页面审查 Worker；
- 按钮/图片/平台角标/轮播箭头等语义识别；
- DOM + 视觉 + 交互联合判断；
- fixtures 与 precision/recall 回归；
- Workflow Authoring 共用同一套 Worker 评测。

完整原语缺口：[primitives-gap.md](primitives-gap.md)

详细约定：[worker-design.md](worker-design.md)

#### P1-10 工具面收敛

目标：同一能力只给 agent 一个入口。

- 终端工具统一为 `bash`，由宿主说明命令语法。
- 安全模式为默认，shell 模式用显式参数/权限开启；
- 页面快照、页面语义、元素匹配、页面审查继续留在 tools/worker，不进入 primitives；
- 更新 workers、prompts、测试和文档，避免旧工具名残留。

#### P1-11 Workflow 仓库卫生门禁

目标：把仓库卫生做成 workflow 的验收项，而不是人工提醒。

- baseline / generate / quarantine / inspect / clean / gate / report；
- 禁止结尾 `git add -A`；
- 生成物默认进 artifact；
- 合并前检查未跟踪文件、敏感文件名、diff 大小；
- release gate 要求 hygiene 通过。

详细约定：[workflow-hygiene.md](workflow-hygiene.md)

### P2：市场与生态

#### P2-01 Workflow 发布与版本

- 打包；
- 签名/校验；
- 版本兼容；
- 更新；
- 回滚。

#### P2-02 官方精选 workflow 集

- 每个 workflow 有明确效果；
- 有示例、截图、验收；
- 有维护者；
- 有失败案例说明。

#### P2-03 社区插件市场

- 第三方插件上架；
- 权限审核；
- 评分/下载/版本；
- 沙箱执行。

#### P2-04 推荐与分发

- 按使用场景推荐 workflow；
- 模板组合；
- 用户自己的工作流；
- 不必自己搭 agent。

## 5. 当前执行顺序

第一批只做 P0：

```text
P0-01 Workflow 包契约
P0-02 Workflow 注册表
P0-03 Workflow 市场页面
P0-04 一个官方参考 workflow
P0-05 桌面分发与首次启动
```

完成标准：

> 一个新用户安装 ForChat，在 UI 里安装一个官方 workflow，配置输入，运行成功，看到产物，并且失败时能看懂错误。

在达到这个标准之前，不继续优化 1ms 级启动延迟，也不做社区插件市场。

## 6. 明确不做

- 不做拖拽式 agent 拓扑画布；
- 不把 OCR/素材库/角色卡写进核心；
- 不做没有验收标准的 workflow；
- 不在权限模型完成前开放第三方插件市场；
- 不再为了微秒级调度牺牲事件可靠性。

## 8. 当前进度

```text
P0-01 Workflow 包契约       已完成
P0-02 Workflow 注册表       已完成（API）
P0-03 Workflow 市场页面     已完成（首版）
P0-04 官方参考 workflow     已完成（minimal + 验收）
P0-05 桌面分发与首次启动     已完成首版（unpacked/portable/NSIS 已生成并直接启动验收）
```

契约与注册表文档：

- `docs/workflow-package.md`
- `docs/workflow-registry.md`
- `forchat/workflow_package.py`
- `forchat/workflow_registry.py`

## 9. 产品成功标准


短期：

```text
用户能安装一个 workflow
→ 配好输入
→ 运行
→ 看到结果/产物
→ 知道失败原因
```

中期：

```text
用户可以同时运行多个 workflow
→ 浏览器/手机/服务器触发
→ 小宠物分拣
→ 结果回到日常
```

长期：

```text
精选 workflow 市场
→ 高质量、可复用、可验收
→ 形成个人自动化工作流
```

## 待讨论的 Provider 扩展

2026 年 12 月 22 日核对，留待下一轮评审。现有模型、终端、压缩、Agent 循环、工具管线、服务注册与生命周期见[插件运行时](plugin-runtime.md)。实测外部循环可以更改截断后的动作，但新增的重试服务即使已注册，Worker 模板仍无法选用。工具管线也不能替工作流授权命令。

下一轮逐项评估哪些决策值得开放替换，复用现有服务目录、作用域与版本快照。候选项有重试与恢复、命令策略、拆分调度与任务认领、工作树与合并、预检与正式验收、独验与签发、交付与构建复用、模型上下文与预算。评审时区分策略选择和宿主必须兑现的权限、停止、记账及证据真实性，先用外部实现替换内置策略验证接口。本轮不新增这些服务类型。

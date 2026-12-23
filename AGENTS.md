# AGENTS

给在本仓库工作的 agent（和未来的自己）的规则。先读 `CONTEXT.md` 对齐词汇。

改桌面页面、样式或交互时，先按[双目录开发说明](docs/desktop.md#开发模式)准备 `workbench` 分支，进入 `../front/workbench` 阅读那里的 `AGENTS.md`。正式 React 入口是 `src/forchat/HostApp.tsx`。本分支 `master` 维护 Python 服务和 `apps/desktop` 里的 Electron 窗口、系统对话框与桥接。两个分支分开提交，跨端改动在同源 `/ui/` 上核对。

调整 Heavy、Dot 的需求交接、并行开发、视觉验收或成本测量时，先读[重型项目交付与视觉验收的产品决定](docs/decisions/2026-12-02-heavy-delivery-and-visual-evidence.md)，核对用户当时为什么这样定。

## 五条硬规则（违反即返工）

1. **禁止二次实现**：同一能力只允许一处实现。要加"像 X 一样"的东西，先看 X 能不能扩展；能扩展就不许新写一份。
2. **一次实现，先合并结构相近的东西**：发现两处结构相似（比如两个 registry、两条循环、两套 hook 校验），先合并成一套再往前走，不要"先各写一份，以后再统一"。
3. **依赖只能向下**：`primitives → providers / tools / workflow / runtime`，`apps → runtime`。反向 import 视为架构事故，`tests/test_layering.py` 会拦。
4. **没用的东西及时删**：不保留"可能以后用得上"的代码、配置字段、事件类型、文档章节。删掉比留着便宜——留着的东西会被误用、会被复制、会让后来的人以为它是活的。判据：一个符号若在仓库里没有任何调用点（测试除外），删。
5. **单文件不超过 500 行**：超过就按职责拆（mixin / 纯函数 / 数据声明），不许靠压缩行数糊弄。`tests/test_layering.py` 机械拦截。

## 限制与重试

- **默认不额外设限。** 优先使用模型和工具实际支持的能力。新增或保留限制时，须能指出用户明确要求、外部服务或系统的真实约束，或可复现的技术必要性。可配置本身不能作为设限的理由。限制生效时，向受影响的 Worker 说明原因、影响范围和可行的下一步。
- 区分模型上下文、单次输出、累计用量和用户设定的费用预算。不要为节省成本擅自缩小模型窗口，也不要仅因单次输出触顶或固定重试次数就判定需求失败。尊重用户明确设定的硬预算和停止指令。
- 本地开发的所有 Worker 共用项目内命令执行规则。角色分工、项目与敏感文件边界、交付证据分别处理。重试决策集中在同一策略文件，调用方只提供失败事实并执行决定。

## 分层

```
forchat/primitives/   原语、执行循环、调度、事件、压缩和回放
forchat/workflows/    工作流解释、派工策略、提示词、工具绑定、交付与验收
forchat/providers/    模型接口、模拟模型与各传输实现
forchat/tools/        文件、终端、网页和检查等具体工具，Worker 终端统一用 bash
forchat/skills/       技能加载
forchat/server*.py    HTTP/SSE：server.py 路由 + server_manager.py 运行管理
forchat/exec.py       唯一进程出口：环境脱敏/沙箱/取消/限额都在这里
forchat/subproc.py    受限子进程封装（超时/取消），内部只调 exec.spawn
forchat/stream_exec.py / worker_proc.py   请求级 / 整 worker 子进程（硬中断）
forchat/remote_*.py   分布式执行：共享目录队列 / agent / coordinator 执行器
forchat/__main__.py   只做装配与展示，不含执行逻辑（执行只在 primitives/runtime_worker.py）
```

`Runtime` 按职责拆成 mixin（都 ≤ 500 行）：`runtime.py` 装配与调度、`runtime_worker.py` 执行循环、
`runtime_tools.py` 工具、`runtime_state.py` 续跑/快照/metrics、`runtime_prompt.py` 提示词、
`runtime_compact.py` compact、`runtime_contracts.py` 契约、`runtime_specs.py` schema。

历史包袱已清：旧的单 agent 循环（`agent.py`）和草案契约层（`core/contracts.py`）都已删除，它们和原语层重复。

## 测试（不需要网络/API key）

```powershell
python tests/run_all.py             # 一条命令：全部测试文件 + 分层 + demo + MCP（提交前跑这个）
pytest -q                           # 同一批用例走 pytest（CI 用的就是这个）

python tests/test_primitives.py         # 原语：预算/配置校验
python tests/test_primitives_flows.py   # 原语：派生/hook/并发
python tests/test_primitives_state.py   # 原语：状态/续跑/预算闸
python tests/test_primitives_guards.py  # 原语：scope/停止/快照/重试
python tests/test_tools.py              # 工具：registry/provider/重试/成本
python tests/test_policy.py             # 安全：policy/scope/脱敏/备份
python tests/test_cli.py                # CLI：--check/--inspect/--runs/--prune
python tests/test_server.py             # HTTP/SSE/metrics/鉴权/限流/停止
python tests/test_subproc.py            # 受限子进程：超时/脱敏/内存上限
python tests/test_layering.py           # 依赖方向/领域词/唯一循环/单文件 ≤500 行
python examples/run_demo.py             # 端到端：假 provider 跑一次完整运行
```

真模型只在最后一步接：`providers/deepseek.py` 实现 `Provider.stream`，其余代码一行不改。

## 写 workflow 包

目录：`examples/workflows/<name>/`，含 `workflow.json` + `prompts/*.md`。

- 字段严格校验，拼错字段名会在加载期报错，不会静默忽略；
- 每个模板都要有 `role` 或 `role_file`；
- `can_spawn` 里的名字必须存在；想表达"叶子"就把 `can_spawn` 留空；
- `report` 是完成信号，模板的 role 里必须告诉模型"结束时要 report"。

## 踩坑记录

- **subprocess 捕获输出必须显式 `encoding="utf-8", errors="replace"`**：Windows 默认按 GBK 解码子进程输出，遇到 UTF-8 中文会抛 `UnicodeDecodeError`（本仓库已踩过一次，`run_command` 和 `--check` 的测试都显式传了）。
- **不要用 PowerShell 管道改仓库里的文本文件**：`Get-Content | Set-Content` 会按 GBK 读、UTF-8 写，中文直接变乱码（README 踩过）。改文件用编辑工具，别走 shell 管道。
- **提交前先看 `git status`，不要闭眼 `git add -A`**：真跑会在仓库根留下 `stats.py`、`_n002_selfcheck.py` 这类残留，`add -A` 会把它们带进提交（踩过两次）。运行产物应落在 `.runs/` 或 `examples/projects/` 下。

## UI 规则

- **后端是业务数据的唯一事实来源。** 前端负责展示与交互。浏览器持久存储仅允许主题、密度、布局、展开状态和阅读位置等界面偏好。草稿正文、附件、提议、需求关系、队列、运行、报告、验收和版本由服务端保存和恢复。界面中的编辑缓冲与请求状态只在内存中存在，断线和重启后须按服务端记录核对。不得从演示数据、计时器或用户点击推断真实业务结果。
- **左上角永久不显示产品名、Logo 或 “LOCAL STUDIO” 字样**；侧边栏直接从导航开始。
- **禁止刷新按钮**：不要出现「刷新 / Refresh / 重新加载」按钮，也不要放刷新图标。数据自己更新。
- 轮询间隔按数据性质定：实时触发/收件箱 2s，运行状态 3s，workflow/插件列表 10–30s。
- 页面不可见时暂停轮询；请求不要重叠；同一类自动更新只保留一个 `useAutoRefresh` 实现。
- 不要用手动刷新掩盖后端慢/无响应；先修数据流，必要时显示状态，不要求用户点按钮。

## 工具规则

- 同一能力不允许暴露两个近似的工具名。典型反例：`run_command` 和 `run_shell` 同时给 agent，agent 会两个都试。
- 安全模式应该是同一个工具的显式参数/权限，而不是再注册一个平行工具。
- 领域专用能力（页面审查、视频转码、B 站页面分析）放在 tools/worker/workflow 层，不写成核心原语。

## 仓库卫生

- 仓库卫生是 workflow 的验收项，不是开发者个人习惯；详见 `docs/workflow-hygiene.md`。
- 生成物先进入临时目录或 artifact；日志、截图、探针、缓存默认不入库。
- 界面迭代完成后，删除已被替换的页面、临时预览及其生成副本，并清理旧入口和引用。
- 禁止在 workflow 结尾执行 `git add -A`；合并前检查 `git status`、敏感文件名和 diff 大小。
- 演示/项目产物放独立仓库，不塞回核心仓库。

## 产品目标：自动交付闭环

- 小版本必须能自动完成：编译、测试、页面验收、部署 smoke 和发布报告。
- 设计、实现、QA、视觉验收、部署、观测都应有 agent 负责；人只给目标、看最终报告，不做逐动作审批。
- 高风险操作不靠人工审批：默认在克隆数据库、临时目录、隔离容器或 staging 中执行；生产写入必须有自动 gate、备份、回滚和 smoke。
- 运行必须异步无人值守：不得在 workflow 中途等待用户确认；无法安全继续时选择隔离、回退或跳过，并把问题放进最终报告，主流程继续推进。
- 每个发布必须有版本、commit、测试证据、部署结果和回滚点；不能用手工点击代替验证。
- 必须支持 workflow 的构建、细粒度修改和失败回修；运行时编排画布保持只读。详见 `docs/workflow-authoring.md`。
- 最终默认只输出少量报告；完整日志、截图、中间失败留在 artifact 里按需展开。
- 详细约定见 `docs/autonomous-delivery.md`。

## 提交前

- 新增原语要有对应的 `tests/test_primitives.py` 用例（含"删掉它某能力就表达不出来"的反证思路）；
- 改 `workflow.json` 要保证 `examples/run_demo.py` 仍然通过；
- 不要在 `primitives/` 里出现领域词（B 站、视频、商品…）。

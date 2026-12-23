# ForChat

ForChat 是本地开发工作台和工作流引擎。你可以在项目会话里提交需求，在指定目录运行工作流，再回看代码、Git 版本、报告和验收证据。

工作流可以为实现、审查、构建和发布安排独立 Worker。ForChat 保存运行事件、工作树、候选提交和回执，供后续复查、返修和续跑。

## 安装

在仓库根目录执行。引擎需要 Python 3.10 或更高版本，开发环境推荐 Python 3.12。

```powershell
python -m pip install -e .
python -m forchat --demo
```

`--demo` 使用本地模拟模型，可以直接查看派工、Worker 报告和运行结果。

### 启动桌面端

桌面端和前端使用同一 Git 仓库的两个分支。当前 `master` 是后端与 Electron 桌面壳。改页面与交互请看 [workbench 分支](https://github.com/unfoundname/forchat/tree/workbench) 和 [前端 AGENTS.md](https://github.com/unfoundname/forchat/blob/workbench/AGENTS.md)。初次使用按[双目录开发说明](docs/desktop.md#开发模式)分别克隆到 `ForChat` 和 `front/workbench`。安装 Node.js 22.12 或更高版本后，在 ForChat 仓库根目录执行以下命令。

```powershell
npm --prefix apps/desktop ci
npm --prefix ../front/workbench ci
npm --prefix apps/desktop run build:renderer
npm --prefix apps/desktop start
```

`build:renderer` 只生成服务版 `front/workbench/dist-forchat`。也可以将 `FORCHAT_UI_ROOT` 指向可信的同类构建目录，包含 `index.html` 和 `assets/`。Electron 会启动本机 Python 服务，优先使用端口 `8011`。可用 `FORCHAT_PYTHON` 指定解释器。启用真实模型和浏览器检查时，在同一 Python 环境安装 `.[llm,browser]`。[桌面开发与打包](docs/desktop.md)

业务数据由后端统一保存。工作台只在浏览器中保存主题、密度、分栏等显示偏好。消息、附件、草稿、工作流、排队、验收、签收和版本均从服务端读回。前端独立演示使用单独的构建入口。

### 使用真实模型

在桌面设置或本机环境配置模型供应商。使用 DeepSeek 时可设置 `DEEPSEEK_API_KEY`，兼容的 API 地址与模型可通过 `FORCHAT_BASE_URL`、`FORCHAT_MODEL` 配置。

```powershell
python -m pip install -e '.[llm]'
python -m forchat --workflow examples/workflows/minimal/workflow.json "完成一个可独立验收的任务"
```

## 从需求到交付

1. 在侧栏点「新建项目」并选择文件夹，可使用已有内容或从空目录开始。已有项目从行尾菜单关联文件夹。单击项目收展会话，双击进入项目页。同项目的会话共享右侧工作区，各自保留对话和输入。
2. 在项目会话中直接提问、讨论方案或交代任务，无需切换模式。主会话 Agent 可以查阅项目代码、知识和历史消息，回答时能引用源码位置。默认选择最近的已验版本，也可指定其他已验版本或当前工作目录。
3. 只有需要实际执行时才交接需求。需求驱动工作流中，主控按可交付结果发布需求，选择本轮可用的能力。实现者从共享任务板自行认领。运行拓扑显示实际负责人。同项目已有任务时进入队列。关闭页面不影响运行中的服务。若关闭整个桌面应用，中断的任务可在重开后按状态继续。
4. 使用需求驱动工作流时，每个实现 Worker 负责一项需求，可继续拆分、合并并检查。主控汇总当前候选和独验回执。项目页可查看拓扑、Git 变更、交付文件、截图和已验网页预览。
5. 主控结论和用户验收各自记录。验收通过绑定快照摘要，提出修改会保留原版及其反馈关系。
6. 项目「远程」默认使用局域网直连。对方开启「本机接收」，本机从附近设备中选择它，输入八位配对码即可发布已验收的 ZIP、启停应用、查看日志和回滚。可选 SSH 连接或单独请求 Windows 桌面协助。详见[配对和部署说明](docs/project-deployment.md)。

| 层 | 主要职责 | 入口 |
| --- | --- | --- |
| 原语 | Worker 循环、调度、事件、上下文、文件指纹与回执 | `forchat/primitives/` |
| 工作流执行 | 派工和认领规则、合入预检、项目命令、独验与签发 | `forchat/workflows/` |
| workflow 定义 | 声明 Worker 模板、工具、派发规则和验收范围 | `examples/workflows/` |
| 运行实例 | 执行本轮目标，保存输入、事件、候选和回执 | 应用数据目录下的 `.runs/<run-id>/` |

关于目录和运行装配，见 [架构](docs/architecture.md) 和 [项目术语](CONTEXT.md)。

## 运行服务

进入「插件」可查看提供的服务、依赖、使用方和当前状态，并启动、停止或重启插件。在「设置 → 运行服务」选择默认执行循环、终端、压缩和工具管线。在「Worker 执行范围」按工作流和模板覆盖这些选择，还可以缩小工具清单。更改应用于新任务和新终端。已有运行保留自己的绑定。

内置实现与第三方 v2 插件通过同一个 `register(ctx)` 接入。[项目阅读示例](examples/plugins/readme-first/plugin.py)通过 `ctx.require` 复用内置 Agent，并提供可选的只读管线。点开运行拓扑里的 Worker 可查看该次执行实际使用的服务和工具。安装步骤、权限和协议见[插件运行时](docs/plugin-runtime.md)。

项目会话和需求驱动开发支持 [PTC 批量查询、工具并发和原文回查](docs/plugin-runtime.md#ptc-与工具并发)。Worker 可在一次 `run_code` 调用中读取并过滤多份文件，只返回所需片段。长输出会自动裁剪，原始回执按编号回查。

在运行拓扑打开「共享任务板」，可以查看每个需求的认领人、前置任务、验收目标和合入状态，点击负责人定位到它的工作树。后台命令和最近唤醒沿用同一份运行记录。具体行为见[需求驱动工作流](examples/workflows/requirement-driven/README.md)。

## 项目开发工作区

打开已关联目录的项目，在右侧新标签页选择「终端」「代码编辑器」「Git 管理」或「后台进程」。也可以右键项目名进入。按 Ctrl 加反引号可直接打开终端，Windows 默认使用常驻 PowerShell。编辑器的 Ctrl+S 保存到当前工作目录，Git 页可查看差异、暂存、提交、切换和合并分支。

在右侧工具条点「切换工作区」，选中一个 Worker，终端、编辑器、Git、浏览器和后台进程会跟着切到它的工作树，并保留正在使用的工具。也可在运行拓扑中选中实例。需要手动修改时，在终端点「暂停并接管」，保存后点「交还并继续」。详见[切换 Worker 工作区](docs/desktop.md#切换-worker-工作区)。

从运行拓扑的「运行诊断」查看长时间等待、重复打包、工具结果和各 Worker 的分轮费用。「全局调度 → 费用统计」按项目、模型和回执日期核账。「工作流 → Worker 库 → 能力评价」可查看同一模板的独验、返修、耗时和协调表现。详见[诊断与费用](docs/desktop.md#诊断与费用)。

项目名旁的脉冲图标显示检测到的服务数。点开可查看来源、进程号、端口和持续时间。满 30 分钟会标色提醒，手动启动的服务不会因超时或离开项目被停止。可单独停止，也可一键停止长时服务。详见[开发工作区](docs/desktop.md#项目开发工作区)。

## 浏览和选取网页元素

在项目里打开「浏览器」，桌面端可以输入 HTTP 或 HTTPS 地址，也能从列表打开已验网页。HTML 附件、项目文件和交付文件先显示源码，点「网页预览」切换到静态页面。点「选取元素」后悬停查看范围和尺寸，点击把元素引用到会话。方向键 ↑、↓ 可以切换到父元素再返回，Esc 退出。原有草稿会保留，发送前可以检查定位路径和样式。详见[浏览区域说明](docs/desktop.md#浏览区域)。

## 知识库

在项目里打开侧栏「知识库」，新建知识或导入 UTF-8 Markdown、TXT。常用的短约定可以设为「启动加载」，主控、实现和独验在首轮就能看到。详细资料默认「按需读取」，由 Worker 搜索和分段查阅。点「如何加载」核对下次带入的条目或暂停加载。

个人 Dot 和项目资料分区保存。项目运行冻结当时的项目知识，续跑沿用同一份快照。资料不进入交付文件，验收结论仍以当前候选的实测回执为准。详见 [知识库接口](docs/api.md#知识库)。

## 需求驱动开发

在项目会话选择 [需求驱动开发 V5](examples/workflows/requirement-driven/README.md)。一个 Work 就是一项需求。主控和每层协调者从[Worker 库](examples/workflows/requirement-driven/WORKERS.md)选择适合交付该结果的模板，用 `dispatch` 同批派工，`shared` 可带上共用接口和样例。实现者可以直接完成或继续拆分。共享同一实现的多个场景通常由一人完成。每层用 `wait` 收取直属回执、合入提交，并从本层入口验证组合效果。

实现 Worker 在独立 Git 工作树随时自测，交付合并时再提交。报告先保存，缺证据时可补交。主控管理初始化、依赖和交付，在整合根直接执行项目已有的构建、打包和验包入口。缺失的产品实现、脚本和配置随对应需求交给实现者。独立 Worker 复核最终候选，通过后主控签发。本工作流跳过实机安装。

V5.8.1 本地项目的所有 Worker 使用统一终端，普通开发命令与正式交付取证分别处理。主控的项目提交与工作流合并都纳入整合历史。目录输出核对文件集合和内容，清单更正后以重新执行的结果为准。新报告只收 PASS、FAIL，历史记录原样保留。独验发现有明确负责人的缺陷时，续派给原实现者并保留最终独验要求。详见[工作流说明](examples/workflows/requirement-driven/README.md)及[本地开发边界](docs/isolation.md)。

V5.7.0 的 `preflight_before_package` 让主控在出包前看到缺少的行为检查和联调证据。实现者用 `on_merge` 标出额外依赖文件或目录。整合时只展开已提交的文件。预览与验包各按实际依赖启动。预检只提供反馈，正式检查与独验分别执行。

V5 默认最多并发执行 16 个子实例。每层都能按已通知的中间提交派出依赖项，普通进度可以随下一轮交接。相邻且标明 `parallel: true` 的独立检查并行执行，共用资源或有依赖的步骤保持串行。运行拓扑里的 Worker 详情按项显示结果、耗时和待补说明。

打包脚本将安装包、压缩包和发布清单列入 `outputs`。每一次检查把日志、耗时和诊断输出写到 `FORCHAT_EVIDENCE_DIR`，避免验收本身改写交付文件。补交文档和重复取图时，宿主核对原始回执和文件哈希。新增交付物进入主控与独验的共同验收范围。运行报告分开统计内部 Worker 首轮和最终通过情况，列出每个实例的交付轮次、最长排队时间和工具达成数，并按工具汇总达成、待处理和未通过次数。

界面状态在验收项声明 `required_image`。开启模型读图后，用 `browser` 的 `checkpoints` 一次取得多个连续状态，`read` 可打开自己的截图。主控把整合目录里实测过的页面入口交给独验，独验重新操作、看图并核对断言。项目需求和 Worker 详情呈现约定、预期和本轮回报。历史运行按启动时的工作流快照回放。

## Heavy 的当前状态

[Heavy](examples/workflows/heavy/README.md) 面向涉及多个领域的大型项目。主控核对确认需求、编写架构方案、冻结首批切片所需的契约，并尽早派出可以开工的任务。实现由前后端负责人承担。主控直接安排环境、整合和独立终验，在整合候选上亲自执行已有的构建、测试、打包和验包命令，核对证据后签发最终报告。

small message 2 当前使用项目级 `package-only`。采用新版宿主启动时，范围会冻结为正式构建、测试、出包和静态验包，保留功能检查与代码审查。签收核对同一候选的安装包哈希和包内载荷。实际安装、首启和复启留待另一次实测。 [宿主签收实现](forchat/heavy_installed_release.py)

最近完整实跑 `project-maintenance-02210cc4d2f04284` 用时 3 小时 15 分 45 秒，13 个 Worker 中 9 个通过。正式安装包已生成并验包，前端独验 30 项通过。原任务范围包含实际安装，安装独验因候选提交与打包回执不匹配未启动。主控已收到阻塞上报，从验包通过到整轮以 `PARTIAL` 收口仍用了约 50 分钟。拓扑、逐条工具异常和两轮对照位于该运行的 `artifacts/post-run-audit/`。

### 已修复并核对

| 问题 | 当前证据 |
| --- | --- |
| Git 查询误清验收回执 | 最近实跑中有回执时执行了 61 次只读查询，误清 0 次。 |
| JSON 字符串形式的打包命令绕过正式签收 | 执行和签收共用参数解析，实跑中该形式进入了正式打包阶段。 |
| 契约校验读取了旧主树 | 现在按 Worker 实际绑定的工作树和权限执行，已有离线回归。 |
| 可恢复的模型断流丢掉当轮 | 现有机制在同一 Worker 的同一逻辑轮重发未提交的请求，保留先前动作。已有离线回归。 |

### 仍待解决

| 问题 | 已确认的影响 |
| --- | --- |
| 开工前串行准备过长 | 最近完整运行第一个子 Worker 在 30 分 52 秒开工，工程打包负责人到 1 小时 30 分 25 秒才接单。 |
| 同一阻塞反复派工 | 前置条件没变时，终验门禁仍被多次调用。需要按实际前置条件和恢复条件控制重试。 |
| 新候选无法交给原打包负责人 | 上轮 Workbench 的切换任务被旧工作树的有效回执跳过。完整 Heavy 现由主控在当前整合提交执行，下一次实跑须核对新候选能重新出包。 |
| 收口通知触发新交付 | 用普通 `send_worker` 告诉已交付的 Worker 停止，会再开启一轮。后续终态可能继续等待这项新任务。 |
| 局部验收与整合验收混用 | 前端候选曾因未合入后端方法反复无法通过，局部检查应绑定本切片，跨端行为交给整合候选。 |
| 开工失败和基准更新 | 已登记但尚未生成快照的 Worker 无法按常规续派。主控的冻结整合检查在基准改变后也可能缺少重新批准的路径。 |
| 需求与交付证据的关联 | 项目已有需求来源、运行和 Git 历史。单条需求与具体 Worker、分支、提交和独验回执的稳定关联仍待补齐。 |

后续复验按恢复条件判断。漏跑检查时，只补当前候选的缺项。请求瞬断时，从原 Worker 的当前轮恢复。已确认外部条件不可用时，上报具体阻塞与恢复条件，条件变化后再派。必验项卡住时保留已有成果、推进独立工作，并按实际完成范围收口。

场景约定与历史证据见 [产品决定](docs/decisions/2026-12-02-heavy-delivery-and-visual-evidence.md) 和 [Heavy 运行复盘](docs/decisions/2026-12-03-heavy-run-retrospective.md)。

## 常用命令

| 操作 | 命令 |
| --- | --- |
| 校验 workflow 配置 | `python -m forchat --check examples/workflows/minimal/workflow.json` |
| 创建最小 workflow | `python -m forchat --init my-workflow` |
| 列出历史运行 | `python -m forchat --runs` |
| 查看运行树、报告和消耗 | `python -m forchat --inspect "<运行目录>"` |
| 继续同一运行 | `python -m forchat --resume "<运行目录>" "继续完成本轮任务"` |
| 恢复单个 Worker | `python -m forchat --resume-worker "<运行目录>" "<worker-id>"` |
| 启动本机 HTTP 服务 | `python -m forchat --serve 8000` |
| 查看工具、模板或扩展 | `python -m forchat --tools` · `--workers` · `--skills` · `--plugins` |

续跑保留同一事件流、Worker 快照、累计消耗和历史报告。可用 `--additional-tokens`、`--wall-seconds` 和 `--round-limit` 显式配置后续窗口。 [HTTP API](docs/api.md) · [项目维护](examples/workflows/project-maintenance/README.md)

整合分支需要先核对原工作树时，以下命令将待合入、待返修和排除项写入新输出目录的 `slice-reconciliation.json`。

```powershell
python -m forchat --integration-recheck "<项目目录>" integration "<原运行目录>" "<新输出目录>" --reconcile-only
```

### 单 worker 评测

通过真实模型执行单个 Worker，并用固定检查器核对结果。运行目录会分别记录 Worker 的报告和独立评测结论。

```powershell
python -m forchat --eval-worker reviewer --case examples/worker-evals/false-acceptance
```

[Worker 设计](docs/worker-design.md) · [评测案例格式](examples/worker-evals/README.md)

## 开发与验证

```powershell
python -m pip install -e '.[dev]'
python tests/run_all.py
```

常用入口包括 `forchat/` 引擎、`apps/desktop/` 桌面端、`examples/workflows/` 工作流和 `tests/` 离线测试。Windows 的应用数据目录默认为 `%LOCALAPPDATA%\ForChat`，可通过绝对路径形式的 `FORCHAT_DATA_DIR` 覆盖。新运行记录写入其中的 `.runs/`，配置和会话也保存在该应用数据目录中。

工具权限、进程隔离、挂载和网络策略由不同层负责。使用外部插件、远程队列或部署运行环境前，按对应文档配置权限边界。 [贡献指南](CONTRIBUTING.md) · [安全策略](SECURITY.md) · [运行隔离](docs/isolation.md) · [部署沙箱](docs/sandbox.md) · [分布式执行](docs/distributed.md)

## 文档导航

- [完整索引](docs/README.md) · [桌面开发与分发](docs/desktop.md) · [HTTP API](docs/api.md)
- [编写工作流](docs/workflow-authoring.md) · [工作流包](docs/workflow-package.md) · [自动交付](docs/autonomous-delivery.md)
- [扩展、技能与 MCP](docs/extensions.md) · [插件运行时](docs/plugin-runtime.md) · [浏览器扩展](apps/browser-extension/README.md)
- [最小工作流](docs/workflows/minimal.md) · [前端交付示例](examples/workflows/frontend-reconstruction/README.md) · [批量项目交付](examples/workflows/project-delivery/README.md)

# ForChat 桌面前端接入

同一份新办公桌，两个入口。宿主提供同源 HTTP 服务和 Electron 主窗口。前端只使用当前服务协议，不导入旧 renderer 的组件、存储或状态。[宿主测试夹具](../tests/helpers/hostFixture.ts)使用隔离的请求与响应，真实联调请从服务的 `/ui/` 进入。

## 运行方式

1. 在 workbench 执行 `npm run build:forchat`。将 `dist-forchat/index.html` 与整个 `dist-forchat/assets/` 作为静态资源提供在同源 `/ui/`。生产入口的脚本和样式使用相对路径，不能只复制 HTML。
2. 正式包只编译服务入口，地址为 `/ui/` 或 `/ui/index.html`。请求发往页面所在源的根路径。服务或资源失败会显示相应错误，绝不替换成样例。若服务启用令牌，凭据由受信宿主处理，前端不将令牌写入链接或页面存储。
3. Electron 标题栏保留拖动区域和右上角的系统窗口控件空间。原生模式隐藏网页模拟的最小化、最大化、关闭按钮。点击“新建项目”或在项目行尾菜单选择“关联文件夹”使用 `chooseProjectFolder()`，已绑定目录通过“在资源管理器中打开”调用 `openProjectFolder(projectId)`。没有 preload 时不能从网页取得本机文件夹权限。
4. `npm run dev` 的根页面和直接用浏览器打开的 `dist/workbench.html` 仍是独立演示。请勿将演示文件当成桌面接入入口。

### 深链

| 目的地 | 示例 |
| --- | --- |
| 调度 | `/ui/` |
| 项目首个可见会话、指定会话 | `/ui/?project=PID`、`/ui/?project=PID&session=SID` |
| 项目概览、目录、需求和 Git | `/ui/?project=PID&page=project`，也可指定 `files`、`requirements`、`git` |
| 指定运行及交付证据 | `/ui/?project=PID&run=RID&page=graph`、`/ui/?project=PID&run=RID&page=delivery` |
| 项目版本 | `/ui/?project=PID&page=versions` |
| 工作流、Worker 库、比较 | `/ui/?workflow=ID`，也可附加 `&page=workers` 或 `&page=compare` |
| 知识库、指定插件 | `/ui/?page=knowledge&project=PID`、`/ui/?plugin=ID` |

### 用户工作路径

- 在项目里打开“知识库”，默认进入该项目。顶部“如何加载”显示服务端的加载预览和全局开关。导入 UTF-8 Markdown 或 TXT 后核对正文，按需读取和启动加载二选一。新增、编辑、删除及版本核对使用 `/memory` 接口，导入的原文件和编辑缓冲只留在当前窗口内存。已启动任务的快照保持不变。

- 打开项目目录，核对项目名和“使用已有内容”或“从空目录开始”。`POST /projects` 同次绑定工作目录，随后创建会话。已有项目关联目录走 `POST /projects/{pid}/source`。第二步失败时保留项目 ID，重试新建会话不重复注册项目。
- 新会话优先使用服务端已启用的 `requirement-driven`。已有会话遵从原绑定，空绑定按服务端规则映射到 `project-maintenance`，停用或未安装时明确提示。用户可在输入框上方核对工作流和起始版本。
- 直接发送由服务端按草稿版本保存原话、原件和待处理意图，服务独立整理并派发。需要补充时展示问题，明确且满足条件时才启动。已保存的待确认提议仍可调整后手动开始。
- 侧栏单击项目只收展会话，双击进入项目页。运行和工作树分别从项目页、拓扑和工作区菜单查看。项目和会话行尾菜单使用服务端导航接口，归档后可在设置里恢复。
- 主会话按来源消息关联思考内容。普通回复读取 `reasoning`，需求准备时读消息的 `workReasoning`，完成后读 `work[].reasoning`。忽略会话内部摘要。
- 同项目多个会话共享右侧标签、打开的文件、阅读位置和分栏。左侧文字、附件和未提交提议按会话隔离。浏览器只在内存中暂存输入与请求，草稿写入服务成功后可跨窗口恢复。检测到其他窗口修改时保留输入，提示核对已保存版本。主题、密度、侧栏折叠、分栏比例和工作流画布位置属于界面偏好，键名使用 `forchat.ui.v1.` 前缀。
- 在调度或消息上打开真实拓扑，按 Worker 或需求查看、定位、缩放、查看时间线。右侧新标签可打开项目文件、需求、Git、项目版本与运行证据。桌面分栏和浮动会话复用同一聊天输入状态。
- 时间线按 `checks_result.items` 展示各项检查的结果、耗时和失败退出码，整批结论取 `passed`。`report_pending` 表示已保存草稿，`detail` 显示待补材料。旧记录仅展示已有数据。

## 服务对应关系

| 操作 | 当前约束 |
| --- | --- |
| 读取工作区 | `GET /workspace`、`/projects`、`/workflow-templates`，按项目 ID 和运行 ID 归属。只有服务端确认是独立空归档、未含草稿且所有运行有可追踪来源时才返回 `archiveOnly=true`。界面只按标记折叠，不会逐个读取会话正文。 |
| 提交任务 | `POST /sessions/{sid}/draft` 按 `version` 保存草稿。发送时 `POST /sessions/{sid}/messages` 只传 `requestId`、`draftVersion` 和 `submitDraft` 的项目、工作流 ID 与服务端支持的 Agent 标志。消息和原件保留服务端分配的身份，客户端关闭不取消已收到的需求。 |
| 起始版本 | 当前目录为 `baseMode=working-directory`、`baseRunId=null`。快照来自 `GET /projects/{pid}/versions` 的有效 `kind=accepted` 项，记录版本号、父运行与 SHA-256。默认起点使用 `maintenance.acceptedRunId`，不能将归档、普通 Git 提交或用户反馈当作已验快照。 |
| 源会话与归档 | 运行按 `taskSource.sessionId`、`taskSource.messageId` 回到原话。启动回执中 `session_id` 可为单独的归档会话。若没有可核实来源，不能借用另一个项目的会话。 |
| 观察与控制 | `GET /runs/{id}/graph?timeline=1` 按 revision、append_to 和 unchanged 处理增量。游标不符时重取完整图。实例按运行与 Worker ID 关联，续派看 delivery，替换使用 old/new。需求分工和实例详情复用 `acceptanceCases`，按 `stage` 显示派工约定、整合增补或独验范围。`reportedStatus` 与 `observation` 只显示当前轮次的 Worker 回报。命令结果与图的执行器状态分开。暂停观察只影响界面。向主控发消息收到 202 仅表示排入队列。 |
| 文件与证据 | 交付只展示 graph.delivery 的 files、checks、handoffs 和 verdict。失效检查单列。交付文件按 location 逐段编码，请求带服务端提供的摘要并核对返回内容，409 提示版本变化。运行附件走 artifacts，版本文件使用服务端给出的本项目产物地址，项目目录走 repository 和 repository-file。 |
| 同步 | 统一使用 `useAutoRefresh` 与同一调度器的 `watchRefresh`。工作区和运行图约 3 秒，触发记录 2 秒，工作流与插件约 20 秒。页面不可见时暂停自动读取，恢复可见后补读。用户动作产生的回执可触发及时对齐。正常页没有手动刷新入口。 |

## 后端业务归属

- `GET /workspace` 中的 `capabilities` 标明可用操作。按服务端版本能力选择接口，连接失败只显示同步错误。不能从独立演示恢复项目、填充空状态或推导签收。
- 会话的 `messages` 与 `work` 按原始消息 ID 关联。输入框统一发送消息。服务端声明 `sessionAgent` 时，提交的 `submitDraft` 附 `agent: true`。讨论和追问按 `reply_to` 读取，只有后端交接需求后才显示 `work`。分工方案显示模板与目标，实际实例和执行结果从运行读取。旧草稿保留原文、引用和附件，显式提交时按版本核对发送方式。整理中的消息携带 `pendingWork`，失败保留 `workError`。明确选择的历史版本保持固定。等待前序交付时，由服务器选择接续的已验快照或记录阻塞原因。
- `task-draft` 的保存与撤回及 `task-start` 都核对 `workId` 和 `revision`。父需求通过 `parentWork` 的运行、Worker、轮次定位。追加指令保留请求编号。旧轮次或被替换的实例不能接替当前负责人收信。
- `POST /projects/{pid}/runs/{rid}/review` 核对快照摘要。机器检查、用户验收、反馈产生的 `revisionOf` 和增量起点是不同字段。静态网页在独立受限地址预览，不能访问主文档或桌面桥。
- 右键管理项目、会话时调用各自的 `navigation` 接口。设置中的模型与凭据写入服务端，密钥不回显。浏览器偏好同时校验键和值，不接收业务对象。
- Git 变更列表、逐文件差异均从 `git-history` 获取，指定运行时保留 `runId`。插件页使用 `/plugins/catalog/manifests`，查看目录不启动进程插件。
- 工作流可新建、派生、按节点另存新稿和启停草稿。编排画布区分模板数量、并发执行、活跃上限和累计上限。版本关系取自 `/workflows/{id}/history`。评测列表取自 `/workflows/{id}/evaluations`。准备新评测时才读取 `validation` 的工具与案例，开始后按服务端任务编号取结果。仅对同工作流、范围、Worker、案例、模型与样本的结果进行比较。

## 复验

宿主自动回归使用隔离服务和模拟 preload。ForChat 仓库的 `tests/test_workbench_journey.py` 另外使用真实 HTTP、浏览器和本地确定性模型验证服务生命周期。Windows 桌面端从 ForChat 仓库运行 `npm --prefix apps/desktop run build:renderer` 和 `npm --prefix apps/desktop start`。

- `npm test` 会先检查类型并生成服务版、普通站点和离线文件，再运行浏览器与模型用例。
- 仅复验宿主适配时，构建后运行 `npx playwright test host-`。测试通过 [隔离服务夹具](../tests/helpers/hostFixture.ts) 拦截所有站点资源和 API 请求，未声明的路径直接失败。浏览器测试不调用用户的实际 ForChat 服务。
- [工作区与目录](../tests/host-main.spec.ts)、[项目共享与隔离](../tests/host-shared.spec.ts)、[消息和启动](../tests/host-chat.spec.ts)、[运行拓扑](../tests/host-graph.spec.ts)、[交付](../tests/host-delivery.spec.ts)、[版本与评测](../tests/host-workflows-eval.spec.ts)。

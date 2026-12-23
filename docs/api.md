# HTTP API

ForChat 的本地 API 由 sidecar 提供。默认只监听 `127.0.0.1`。

如果设置了 `FORCHAT_SERVER_TOKEN`，所有请求都需要以下请求头。

```http
Authorization: Bearer <token>
```

## 健康与页面

```text
GET /health
GET /ui/
GET /workspace
GET /metrics
```

办公桌使用 `/ui/` 作为资源基路径，与 API 同源。静态资源目录由 `FORCHAT_UI_ROOT` 或[开发目录约定](desktop.md)确定。

`GET /workspace` 是工作台初始和增量对齐的入口，返回 `projects`、`batches`、`dot` 和 `capabilities`。项目含会话、运行和 `maintenance`。队列、可操作状态和用户验收结果以服务端回执为准。JSON 响应禁止缓存。

## 设置

```text
GET  /settings
POST /settings
```

`POST /settings` 可更新：

```json
{
  "DEEPSEEK_API_KEY": "...",
  "FORCHAT_MODEL": "deepseek-flash",
  "FORCHAT_BASE_URL": "https://api.deepseek.com",
  "network_isolation": true,
  "worktrees": true,
  "memory_mb": 512,
  "run_memory_mb": 2048,
  "run_cpu_seconds": 300,
  "run_disk_mb": 4096
}
```

## 模型路由与检验子需求

`GET /settings` 返回不含密钥的 `chat_providers`、`worker_models` 和 `model_revision`。本机工作台可在 `POST /settings` 中携带原 `model_revision`，以及供应商增量 `provider_updates` 和完整的 `worker_models`。供应商沿用 `id`、`base_url`、`models` 及可选的 `api_key`。分配表包含默认值 `default`、允许列表 `allowed` 和按工作流 ID、模板名组织的 `templates`，取值为 `供应商ID:模型ID`。配置冲突或引用未知模型时整次拒绝保存，保留原配置。

`dispatch.children[i].model` 覆盖本次新实例的模板默认值。运行记录只存模型标识与供应商地址指纹作为路由依据。图节点的 `modelChoice` 是实际选择。计费和压缩按实际模型处理。

新独验节点保留 `parent`，并携带 `workKind=inspection`、`reviewOf` 和稳定 `workId`。独验预检中的 `review_work_id` 单独保存，不能作为实现切片合并或继续派产品需求的凭据。图的 `workCounts.product` 与 `workCounts.inspection` 分开计数。仅有旧复核证据的节点可显示 `reviewOf`，不会被补写为新需求。时间线的 `traceIndex` 可用于查询同一实例的 `history?view=trace&index=<序号>`，展示前核对事件、实例、时间和交付轮次。

## 诊断、费用和能力评价

以 `GET /workspace` 的 `capabilities.runDiagnostics` 判断是否可用。所有计数和比率都由服务端结合运行事件和回执计算。调用方不能提交评价、计费记录或 Git 路径。

| 请求 | 服务端返回 |
|---|---|
| `GET /runs/<id>/diagnostics` | 本轮时间、首次派工、并发、工具、金额、需关注事项和 `workers`。每个实例含 `times`、`waits`、`packages`、`issues`、`models`、`deliveries` 和 `review`。实时 `capacity` 来自本机调度器。相邻打包提交的变更类别只向授权的本地工作台提供 |
| `GET /runs/<id>/workers/<worker>/history?view=trace&issues=1` | 同一实例的异常或检查未通过回执及配对的调用摘要，沿用脱敏后的 `traceIndex` 和 `callTraceIndex` |
| `GET /insights/expenses` | 所有已索引的模型用量，按项目、模型、回执日、小时和运行分组。热力图使用 `hours` 的 `hour`、`usage.input` 和 `usage.hitRate` |
| `GET /projects/<id>/expenses` | 只汇总本项目关联的运行。两个费用入口都接受 `period=today\|week\|month\|all`，默认 all，按北京时间自然日计算 |
| `GET /workflows/<id>/performance` | 按生效模板及模型区分的历史样本、通过率及分母、平均费用、耗时、关联返修、并发和近期样本 |

`usage.costs` 按币种列出已知金额，`complete` 表示是否齐全，`missing` 和 `unpriced` 分别表示缺回执和缺价格的请求数。未记录的缓存比例或通过率返回 null。历史汇总的 `indexing` 和 `errors` 表示索引状态及未能读取的记录数。金额按当时的回执统计，不用当前价目表补算。

## 运行

```text
GET  /runs
GET  /resources
GET  /runs/<id>
GET  /runs/<id>/live
GET  /runs/<id>/events
GET  /runs/<id>/graph
GET  /runs/<id>/plans
GET  /runs/<id>/artifacts
GET  /runs/<id>/artifacts/<path>
GET  /runs/<id>/delivery-files/<path>?sha256=<sha256>
POST /runs/<id>/stop
POST /runs/<id>/pause
POST /runs/<id>/resume
POST /runs/<id>/message
POST /runs/<id>/workers/<worker>/stop
POST /runs/<id>/workers/<worker>/replace
```

`GET /runs/<id>/graph?timeline=1` 返回含交付和时间线的拓扑。按需求派工的节点可返回 `acceptanceCases`。每项含 `name`、`setup`、`expected` 和 `stage`，来源分别为 `dispatch`、`integration` 或 `review`。`requiredImage` 表示截图要求，`reportedStatus` 和 `observation` 只对应本轮 Worker 报告。`revision` 用于增量读取，`append_to` 必须与已有游标吻合。`POST /runs/<id>/message` 可带 `worker_id`、`delivery` 和 `requestId`，服务核对接收人及交付轮次。202 只表示指令已入队。Worker 停止和替换同样核对轮次。

新运行的 `checks_result` 事件可附带 `items`，按声明顺序提供检查名 `name`、`status`（`pass`、`fail`、`not_run`）、`elapsed_ms`、`exit_code` 或 `error`。单项脚本通过后，完整回执仍要核对候选和基准，整批结论取服务端 `passed`。`report_pending` 的 `detail` 提供待补内容。未执行的检查预检拒绝可通过 `tool_rejected.tool_call_id` 定位。旧记录没有的字段留空。

`POST /runs/<id>/resume` 对暂停或排队中的运行传空对象即可恢复。对已结束、保留原根快照的运行，还可以传入继续执行的要求。

```json
{"text":"继续完成原要求并验收","additional_tokens":1000000,"wall_seconds":3600,"until_complete":true}
```

续跑使用同一个 run、根 worker 和工作区，保留累计账本与历史报告。`additional_tokens` 为本次请求一次性增加的额度，
`wall_seconds` 为后续阶段窗口。`until_complete` 在非 PASS 业务结果后继续原根，不绕过明确停止、硬预算或基础设施错误。
运行中的追加指令使用 message；不能借 resume 参数静默更改活跃运行。成功返回 200，未知运行返回 404，
活跃状态冲突返回 409；参数、恢复快照或执行租约校验失败返回 400，并附具体原因。

可选 `round_limits` 为 `{模板名:正整数}`，用于延长该模板 worker 每轮交付的轮数窗口，例如
`"round_limits":{"ui_component":1000}`。模板须已存在且原窗口有限，新值不得降低当前窗口。
额度记录在追加事件中并在重启后恢复，原 workflow 快照、上下文、token/时间账本、权限与验收要求保持原语义。

`GET /runs/<id>` 返回 run 摘要，包含：

```json
{
  "resources": {
    "limits": {
      "memory_mb": 512,
      "run_memory_mb": 2048,
      "run_cpu_seconds": 300,
      "run_disk_mb": 4096
    },
    "disk_exceeded": false
  }
}
```

`status` 反映观测到的运行状态。持有执行锁的外部进程显示为 `external`，无法确认执行器时显示为 `unknown`。
`alive` 表示运行处于排队、执行或暂停状态。只有调度器持有的运行支持当前服务的暂停和停止操作。
`finished` 表示当前阶段的结束事件已经落盘。恢复项目验收时使用该字段确认存在终态，避免把中断当作已结算。

启动 workflow：

```text
POST /workflows/<id>/run
{
  "goal": "目标",
  "run_memory_mb": 2048,
  "run_cpu_seconds": 300,
  "run_disk_mb": 4096,
  "secret_handles": {"TOKEN": "<handle>"}
}
```

## Secret

```text
POST /secrets
POST /secrets/<handle>/revoke
```

创建只返回 handle，不返回 value。

## Workflow

```text
GET  /workflows
GET  /workflows/reusable-workers
GET  /workflows/<id>
GET  /workflows/<id>/runs
GET  /workflows/<id>/history
GET  /workflows/<id>/definition
GET  /workflows/<id>/nodes/<worker>
GET  /workflows/<id>/evaluations
GET  /workflows/<id>/evaluations/<job>
GET  /workflows/<id>/validation
POST /workflows/create
POST /workflows/<id>/nodes/<worker>/draft
POST /workflows/<id>/evaluations
POST /workflows/<id>/run
POST /workflows/<id>/enable
POST /workflows/<id>/disable
POST /workflows/install
GET  /workflow-templates
```

`GET /workflows/reusable-workers` 列出库内全部原模板。`standalone` 表示该模板不依赖下属或上级检查回执，`mcp_tools` 列出原模板所需的 MCP 工具，`cases` 是原模板的评测案例 ID。用 `reuse` 创建带案例的脚手架时需同时满足独立使用和具备案例。可选 `capability` 提供可挂到需求执行模板的说明及技能。某个工作流中实际可用的模板和派发边界，以 `/workflows/<id>/definition` 中每个节点的 `can_spawn` 为准，不能从库清单推导工具权限或能力评分。

新建草稿可选 `preset` 或 `source_id`。节点微调提交 `baseDigest`、`raw` 和 `roleText`，通过配置校验后另存草稿。评测历史列表只读任务记录。准备新评测时读取 `validation`，此时才需要加载可用工具。POST 评测时使用 `mode=package` 或 `mode=worker` 加 `worker`、`case`，可选同条件的 `baseline`。

## 插件

```text
GET  /plugins
GET  /plugins/catalog/manifests
GET  /plugins/<id>
POST /plugins/register
POST /plugins/install
POST /plugins/<id>/start
POST /plugins/<id>/stop
POST /plugins/<id>/restart
POST /plugins/<id>/grant
POST /plugins/<id>/revoke
```

办公桌插件目录使用 `/plugins/catalog/manifests`。它只读本地声明和授权摘要，不启动进程插件。`/plugins` 还会初始化插件运行时。

安装本地目录、zip 或 HTTPS URL：

```json
{"path": "D:\\plugins\\demo"}
{"path": "D:\\plugins\\demo.zip"}
{"url": "https://example.com/demo.zip", "sha256": "..."}
```

授权：

```json
{"permissions": ["network"]}
```

## 触发/收件箱

```text
GET  /agent
GET  /triggers/events
POST /triggers/events/<id>/approve
POST /plugins/<id>/ingest
POST /plugins/<id>/settings
```

## 会话

```text
GET  /sessions
POST /sessions
GET  /sessions/<id>
GET  /sessions/<id>/draft
POST /sessions/<id>/draft
GET  /sessions/<id>/messages
POST /sessions/<id>/messages
POST /sessions/<id>/reply-stream
POST /sessions/<id>/navigation
POST /sessions/<id>/start
POST /sessions/<id>/runs
GET  /sessions/<id>/briefs
POST /sessions/<id>/briefs
```

草稿写入附带读取时的 `version`。服务端返回新版本和附件 ID。省略 `attachments` 表示沿用上一版，传空数组表示移除。版本冲突返回 409。`defer` 表示只保存提议，`discussion` 表示只讨论，两者互斥。明确选择的 `base`、引用和上级需求也随草稿保存。

选取网页元素时，在原有 `citation` 的 `runId`、`token` 和 `text` 之外提交 `element`。该对象包括来源 `source`、标签 `tag`、可见说明 `label`、定位路径 `selector`、可见样式摘要 `style`、视口位置 `x/y`、尺寸 `width/height` 和视口尺寸 `viewportWidth/viewportHeight`。坐标和尺寸使用 CSS 像素整数。引用不允许包含表单值字段，网址不得含凭据、查询参数或片段。元素引用与 `parentWork` 互斥。用户提交草稿后，服务端生成消息正文，并在引用有运行 ID 时保留原有返修关联。

支持 `submitDraft` 的服务可将保存过的草稿直接转成消息。以下请求体发送给 `POST /sessions/<id>/messages`，不再上传正文或附件。工作流 ID 必须与会话绑定一致，未绑定时传 null。工作台看到 `capabilities.sessionAgent` 时在 `submitDraft` 内附 `agent: true`，同一个输入框处理讨论和执行。

```json
{"requestId":"message-0001","draftVersion":1,"submitDraft":{"projectId":"p-12345678","workflowId":"requirement-driven","agent":true}}
```

消息回执中的 `pendingWork` 表示服务端正在处理，不代表已派工。用 `GET /sessions/<id>/messages` 回读。讨论及澄清回复按 `messages[].reply_to` 关联原消息。执行请求按 `work[].source.messageId` 关联。`sessionPlan` 记录首批分工建议，实际排队、运行和验收看服务端回执。失败时保留 `workError`。一次提交只需一个请求，不要再发 `reply-stream`。旧请求仍支持明确只讨论和延迟执行的草稿，手动整理提议可返回 `needs_input`。

主会话仅能通过本项目的只读查阅工具获取选定起点的源码。消息的 `agentBase.baseRunId` 为空时引用项目工作目录。指定版本时，`GET /projects/<id>/versions/<runId>/source-file?path=<项目相对路径>` 按项目归属和已验快照摘要核对文件，不回退到其他版本。查阅过程用 `session_action` 返回工具名、对象与是否成功，工具原始输出不复写到对话中。

主会话中的思考文本只取自模型单独返回的字段。已有助手消息沿用 `messages[].reasoning`。需求准备过程中，`/workspace` 只在对应会话上提供 `thinkingRevision` 变更标记。会话消息接口按消息编号提供 `messages[].workReasoning` 片段。完成后从同一来源的 `work[].reasoning` 回读，准备失败时已收到的片段随原消息保留。字段均可缺省。此文本不参与任务卡 JSON 解析，不追加到后续对话、派工输入或运行清单。

## 知识库

仅本机工作台可以管理。范围是 `personal` 或 `project:<项目编号>`，作为 URL 的一段编码。数据保存在服务端会话目录的 `memory` 下。标题最多 120 字，正文最多 8000 字。条目不能包含凭据。

| 请求 | 用途 |
| --- | --- |
| `GET /memory` | 读取 `enabled` 和可用范围 `scopes` |
| `POST /memory` | 传 `{"enabled":false}` 暂停后续会话和新项目运行的资料加载。仍可管理条目 |
| `GET /memory/<scope>?q=&offset=0&limit=40` | 读取 `entries` 和 `hasMore`。`startup.ids` 表示该范围的启动条目，`deferred` 是转为按需读取的数量，`omitted` 是超出运行快照容量的数量。加载预览与搜索、页码无关 |
| `POST /memory/<scope>` | 新建传 `title`、`text` 和 `loading`。编辑时同时传 `id` 与读取到的 `expectedUpdatedAt` |
| `POST /memory/<scope>/forget` | 删除时传 `id`、`expectedUpdatedAt`。返回 `forgotten` |

`loading` 取 `on_demand` 或 `startup`。旧条目和未指定方式的新条目按需读取。启动资料优先装入最近更新的完整条目，预算是 9000 个序列化字符。空间不足的条目仍可搜索和分段读取。项目资料快照上限 12 MiB，优先保留启动条目。保存或删除遇到版本冲突返回 409，客户端保留输入。关闭加载、编辑和删除不会改写已启动任务的快照。

## 项目、需求与交付

```text
GET  /projects
POST /projects
POST /projects/<pid>/navigation
GET  /projects/<pid>/source
POST /projects/<pid>/source
GET  /projects/<pid>/workspace/{document,git,console,stream,services}
POST /projects/<pid>/workspace/{document,git,console,services}
GET  /projects/<pid>/requirements
POST /projects/<pid>/task-draft
POST /projects/<pid>/task-start
GET  /projects/<pid>/git-history
GET  /projects/<pid>/versions
POST /projects/<pid>/previews
GET  /projects/<pid>/deployment
GET  /projects/<pid>/deployment/networks
POST /projects/<pid>/deployment
POST /projects/<pid>/deployment/{discover,probe,status,receive,renew,revoke,detach}
POST /projects/<pid>/deployment/{publish,start,stop,restart,rollback}
POST /projects/<pid>/deployment/{desktop,decision}
POST /projects/<pid>/runs/<rid>/retry
POST /projects/<pid>/runs/<rid>/review
```

- `task-draft` 可用 `action=save` 保存已核对的标题、需求和验收条件，或用 `action=cancel` 撤回排队。两者和 `task-start` 都以 `workId` 与 `revision` 防止覆盖其他窗口的修改。
- 同项目按服务端队列接续。默认起点可跟随前序新发布版本，前序未发布时返回阻塞原因。明确指定的快照保持固定。`revisionOf` 关联返修，`parentWork` 关联上级运行、Worker 和交付轮次。
- Git 历史可按 `runId` 限定到本次工作树。传 `commit` 查看变更文件，再加 `file` 获取单文件文本差异。过大、二进制、保密路径和不属于该提交的文件不会返回差异。
- 预览请求带 `commit` 和 `action=start` 或 `stop`。预览已验网页时 `commit` 为该版本的运行 ID。用户签收的 `review` 请求携带 `snapshotSha256`，与主控的机器结论分开保存。
- 远程管理接口仅限本机。配对、应用与桌面授权各自有独立的回执，字段和生命周期见[项目远程管理](project-deployment.md#接口约定)。

### 本地开发操作

只有可信的本机客户端能使用这些操作。桌面主窗口由宿主附加临时工作区凭据，普通网页、远程接收端和未鉴权的本机服务不具备执行权。在独立启动且显式配置令牌的本机服务中可以使用服务令牌。以 `/workspace` 返回的 `capabilities.projectWorkspace` 判断当前窗口能否使用。

| 项目下的入口 | 请求与返回 |
| --- | --- |
| `workspace/document` | GET 查询相对 `path` 与可选 `revision`。POST 使用 `create`、`mkdir` 或 `save`，保存需带完整 `text` 和上次读取的内容摘要 `revision`，版本过时返回 409 |
| `workspace/git` | GET 读取当前分支、工作区状态、版本和远端，指定 `path` 和 `area=index` 或 `worktree` 时查看差异。POST 带 `version` 和 `action`。支持 init、stage、unstage、commit、branch、switch、merge、revert、continue、abort、fetch、pull 和 push |
| `workspace/console` | GET 读取当前项目终端和进程。POST 的 `action` 可以是 new、run、input、interrupt、background、restart、clear、close、stopChild、takeOver 或 release。中断、关闭、输入和重启需核对通道 ID 与执行代次 `generation`。停止单个子进程还需服务端返回的身份值 |
| `workspace/services` | GET 返回 `serviceStatus`。POST 携带 `action` 和 `ids`。单项 `stop` 只接收一个服务 ID，`stopLong` 只接收已标记的可停止服务 ID。服务重启后旧 ID 失效。服务端重新核对归属、时长和实例，只接受服务 ID，禁止按端口或操作系统 PID 停止 |
| `workspace/stream` | 使用 SSE 读取当前项目的命令输出和状态，`selected` 指定通道。首次返回快照，后续 `append` 表示追加日志，按 `firstSeq` 丢弃已过期的历史。断开连接不会停止任务 |

当 `capabilities.workerSpaces` 为真时，项目清单的 `workerSpaces` 给出每轮实例的 `id`、`run`、`worker`、`delivery`、`kind`、`current`、`terminal`、`lastFile`、`control`、`generation`、`canTakeOver` 和 `canWrite`。工作区 ID 由本机服务分配，仅在当前服务和所属项目内有效。多个 Worker 允许使用相同相对路径。

- 在 `/projects/<pid>/workspace/<id>/` 下访问 `source`、`repository`、`repository-file`、`document`、`git`、`git-history`、`console`、`stream` 和 `services`。终端的 ID 必须匹配工作区。Git 限定本树当前分支，服务只读。已接管的可写工作树可在文件写入及 Git 的 stage、unstage、commit 请求中附带当前 `generation`。服务端同时校验接管状态、代次和文件或 Git 版本。
- `GET preview` 返回此 Worker 的已识别网页地址 `urls` 和本机监听地址 `listeners`，没有已识别的网页服务时可返回静态文件 `file` 和 `revision`。只有明确的网页服务自动打开，其他端口需从进程列表选择。
- `GET /projects/<pid>/workspace/spaces?runId=<run>` 从已完成运行的派工记录恢复仍然有效的独立工作树。恢复后从项目清单读取只读工作区，`archived` 为真。终端摘要来自该 Worker 同一交付轮次的 `tool_result`，不启动命令。

已授权工作台的项目清单通过 `workerTerminals` 列出本机通道摘要，包含 `id`、`run`、`worker`、`delivery`、`name` 和 `control`。用实际通道 ID 查询终端，不能只按 Worker 名称查找。同一个通道的所有控制请求均须携带当前 `generation`。控制权变化或开始新命令后，旧代次返回 409。

- `worker` 表示 Worker 控制中。仅在 `canTakeOver` 为真时发送 `takeOver`。请求成功后等待 `requested` 切换到 `operator`，以 SSE 或新快照为准。
- `requested` 表示等待下一个操作边界。允许 `release` 取消请求。若 `canInterrupt` 为真，可主动中断当前命令。
- `operator` 接受手动 `run`、`input` 和 `interrupt`。手动命令结束后用 `release` 交还。不接受关闭 Worker 终端、派生独立后台任务或重启任务的请求。
- `finished` 只保留输出，可以清空或移除。操作时间线的 `worker_terminal_taken` 和 `worker_terminal_returned` 表示实际交接，后者带 `manualCommands` 条数。

授权后的项目清单、终端快照和 SSE 共享服务端的 `serviceStatus`。其中 `services` 列出服务的 `id`、来源 `source`、名称 `owner`、关联通道或运行、各进程与端口、首次发现时间 `since`、持续分钟数 `ageMinutes` 和标记 `longRunning`。`longMinutes` 默认 30，只控制提醒和手动批量停止的范围。工作流持有的服务以及 PowerShell 自身的监听不参加批量停止。停止请求返回后以服务端再次检测的结果为准，`recent` 保留最近六条结束记录。

## 错误

```text
400  参数/manifest/插件包不合法
401  token 缺失或错误
404  资源不存在
409  状态冲突
429  限流
500  未预期错误
```

Skill/插件/工作流返回的文本错误会尽量保留原文，方便模型自纠。

# 插件运行时与 Provider

ForChat 用同一套接口装配内置服务、受信任的进程内插件和独立进程插件。服务名说明能做什么，插件 ID 决定由谁来做。例如 `compression:standard` 是标准压缩服务，`compression:compact-local` 是随源码提供的离线压缩示例。每个插件对一种服务最多注册一份实现，可以同时提供多种服务。

## 在桌面端试用

1. 选择一个可信的插件。示例位于 [examples/plugins/compact-local](../examples/plugins/compact-local)，包含 `plugin.json` 和 `plugin.py`。
2. 将整个 `compact-local` 目录复制到应用数据目录的 `plugins` 下，或调用本机 `POST /plugins/install`。Windows 默认路径为 `%LOCALAPPDATA%\ForChat\plugins\compact-local`。通过 `FORCHAT_DATA_DIR` 指定的数据目录同样适用。
3. 在「插件」里打开「本地摘要示例」。可以看到它依赖 `compression:standard`。通过安装接口复制后可在详情启动。直接复制目录后重启应用即可加载清单中启用的插件。
4. 在「设置 → 运行服务 → 上下文压缩」选择「本地摘要」并保存。新任务自动压缩时，宿主会生成本地摘要。Worker 主动提交的摘要仍交给标准服务处理。
5. 再切回「自动摘要与原文归档」即可恢复默认行为。停止插件前先检查正在使用它的任务与终端。

程序随附的插件目录只读。新安装的插件保存在用户数据目录。设置环境变量 `FORCHAT_PLUGINS` 会用指定目录替换扫描范围，适合开发和测试。安装目录名要与清单 ID 一致。同名插件不能覆盖已有服务。

## 注册和依赖注入

[示例清单](../examples/plugins/compact-local/plugin.json)声明 `provides` 和 `requires`。宿主在运行插件入口前检查依赖，并把实际实现绑定到别名。

```json
{
  "manifest_version": "2",
  "api_version": "2",
  "id": "compact-local",
  "name": "本地摘要示例",
  "version": "1.0.0",
  "runtime": "process",
  "entry": "plugin.py",
  "capabilities": ["provider"],
  "permissions": ["process"],
  "provides": ["compression"],
  "requires": {"standard": "compression:standard"}
}
```

```python
def register(ctx):
    standard = ctx.require("standard")

    @ctx.provide("compression", label="本地摘要")
    def compress(request):
        if request["mode"] == "manual":
            return standard(request)
        return {"mode": "digest"}
```

- `ctx.provide(kind, handler, label=...)` 也可作为装饰器使用。注册的服务集合必须与清单一致。能力声明包含 `provider` 或 `service`。
- `ctx.require(alias)` 只解析本插件声明的依赖。值可为 `服务名:插件ID` 或服务名。省略 ID 时选择宿主指定的默认项。没有默认项时仅在实现唯一的情况下解析。明确的默认项离线后，不会把数据转到另一个实现。用户为任务选择的服务与清单显式绑定互不覆盖。
- 通用服务接受一个可 JSON 序列化的请求并返回一个值。跨进程的工具调用、服务调用、依赖回调和流式回复复用同一个带请求编号的双向通道。插件的普通 `print` 写到标准错误。
- `ctx.tool(name, description=..., parameters=...)` 注册的工具名为 `<plugin-id>.<name>`。清单声明 `tools` 或 `tool`。参见 [demo-echo](../examples/plugins/demo-echo/plugin.py)。
- `ctx.on_dispose(fn)` 登记无参数清理函数，也可由 `register` 返回清理函数。插件可定义 `start(ctx)` 和 `stop(ctx)`。用 `ctx.emit(kind, payload)` 发送事件，`ctx.log(message)` 输出诊断。

应用内的注册方式见 [builtin_providers.py](../forchat/builtin_providers.py)。`PluginRuntime.mount` 接受同样的服务声明、依赖和注册函数。运行时的调用方只接收已解析的服务绑定。无需在 Worker 模板和调度循环中加插件分支。

## 服务契约

| 服务 | 插件入口 | 调用和结果 |
| --- | --- | --- |
| 模型 `model` | `ctx.provide("model", Model, models=["small"], label="本地模型")` | 工厂接收插件 ID 与模型名列表。实例的 `stream(model, messages, tools=None)` 逐段产生 OpenAI 风格的字典，可包含内容、工具调用和 usage。可实现 `stream_with_cancel(model, messages, tools, stopped)`、`close()` 并声明 `context_window`。 |
| 终端 `terminal` | `ctx.provide("terminal", Terminal, label="本地终端")` | 工厂接收 `session_id` 和可调用的 `stopped`。同一个终端复用实例。实现 `execute(request)` 和 `close()`。清单须声明 `process`。 |
| 压缩 `compression` | `ctx.provide("compression", compress)` | 接收可压缩的对话片段和模式，返回摘要或自动摘要策略。宿主负责校验范围、归档原文和成组保留工具调用与回执。 |

## 执行循环与工具管线

### 从一个 Worker 开始

[项目阅读插件](../examples/plugins/readme-first/plugin.py)通过 `ctx.require("standard")` 获得内置 `agent_loop:react` 工厂。首次开工时，它可以要求宿主先读 README，再把后续观察交给标准控制器。独立的 `tool_pipeline` 则允许选择只读策略。这两个服务可分别选择。插件文件不会因打开设置页而安装。

「设置 → 运行服务」指定默认循环和管线。「Worker 执行范围」选择工作流及模板，在该模板中覆盖执行循环、管线、终端和压缩，或进一步限制工具。已启动实例继续使用当时的注册版本。按模型分配的入口和标识保持不变。

```json
{
  "worker_services": {
    "default": {"agent_loop": "react"},
    "templates": {
      "example": {
        "reader": {
          "agent_loop": "readme-first",
          "tool_pipeline": ["readme-first"],
          "tools": ["read", "grep", "glob", "compress", "report"]
        }
      }
    }
  }
}
```

向 `POST /settings` 写入时，请先读取 `GET /settings`，保留已有模板行，随完整 `worker_services` 一起提交当前 `model_revision`。按工作流 ID 和模板 ID 选择。省略一项表示继承，显式空管线表示此模板没有附加处理器。普通工具权限来自工作流模板，`tools` 只取交集且须保留 `report`。列表使用模型看到的公开工具名。终端和压缩使用本服务目录中的 ID。

### 执行循环

用 `ctx.provide("agent_loop", Factory, label="…")` 注册。宿主为每次启动调用一次 `Factory(scope)`，返回可调用对象。每次传入一个观察对象，返回恰好一个动作。控制器可以请求一次模型推理，也可以根据刚得到的回执直接发起下一步。

| 观察的 `kind` | 何时收到 | 可返回的 `op` |
| --- | --- | --- |
| `start` | 开工、恢复或本轮重启 | `model`、`tool`、`stop` |
| `proposal` | 模型给出了完整的 `calls` 和正文 `text` | `execute` 按原顺序执行整批，或 `stop` 放弃这批 |
| `tools` | 已收到这一批的回执，`results` 与调用同序 | `model`、`tool`、`stop` |
| `text` | 模型只返回了正文 | `model`、`tool`、`stop` |
| `truncated` | 当轮输出不完整，宿主丢弃不完整调用并给出连续截断次数 `attempt` | `model`、`tool`、`stop` |
| `recovered` | 已从待修复的子项汇合结果中恢复 | `model`、`tool`、`stop` |

每个观察都带有 `round`。直接调用的格式为 `{"op":"tool","name":"read","arguments":{"path":"README.md"}}`。其他动作只含 `op`。调用编号由宿主生成。控制器不能自填工具回执、绑定其他实例、修改模型提议或直接宣告验收成功。返回 `stop` 不会签发 PASS。完成必须走模板授权的 `report`，仍按原有独验、证据和交付规则核对。

### 工具管线

用 `ctx.provide("tool_pipeline", Factory, label="…")` 注册。每个实例收到带有 `kind`、`source`、`id`、`name`、`arguments` 的副本。输入来自模型或控制器，分别记为 `model` 和 `agent`。

1. `before` 按配置顺序运行。返回 `None` 继续，返回 `{"deny":"具体原因"}` 拒绝本次调用。前置检查出错时本次不执行。宿主仍会检查生效权限、工作目录、步骤预算、停止信号和验收条件。
2. `after` 逆序处理正常返回的内容。返回 `None` 保留内容，或返回 `{"context":"需要保留的内容"}` 调整后续模型和控制器所见的文本。失败、拒绝和未完成的验收结果不能由插件改判。
3. `result` 按配置顺序分别观察原始结果的上下文视图和宿主判定的 `tool_execution`、`action_result`。返回值被忽略。修改副本或抛出异常均不会改写回执、重跑操作或影响下一位观察者。对于只返回普通文本的扩展工具，成功调用可记录为 `ok`，业务结果仍可能为 `unknown`。

### 隔离和退出

`scope` 包括 `scope_id`、`run_id`、`workflow`、`template`、`worker_id`、`delivery`、`task`、`resumed` 和公开的 `tools` 名单。宿主不交出 Runtime、密钥配置、其他 Worker 的会话或模型的内部推理字段。输入和返回值按 JSON 复制。实例可实现 `invoke_with_cancel(event, stopped)` 感知取消，以及 `close()` 释放资源。插件模块可能同时服务多个 Worker，请把会话可变状态放在工厂创建的实例中，避免使用模块级变量存储对话。作用域隔离不构成操作系统级沙箱。

`worker_services_bound`、`worker_services_released` 记录实际绑定与清理结果，按作用域 ID 配对。拓扑中点击实例，再看「执行范围」即可核对。插件错误通过 `worker_error` 或 `tool_pipeline_error` 记录。执行服务的身份与配置不匹配时，宿主拒绝向新实现转交旧任务的上下文。插件被停止时，已经失效的绑定不能借同名新插件继续工作。

## PTC 与工具并发

`run_code` 用一段受限 Python 语法组合当前 Worker 已获授权且标记为可并发的只读工具。同一程序内相同的 `read` 可复用首次查询的文本。不会跨 Worker 或跨程序复用。`program_finished.reused_reads` 记录命中次数。给模板的 `tools` 加入 `run_code` 并至少保留一个可组合工具。宿主按实际授权生成工具说明，没有可用查询时不发布该入口。需求驱动开发 5.3.0 与项目主会话已经启用。工作区、工具管线、取消信号、路径检查和步数预算沿用普通调用。入口和每次内部查询都计步。

例如，从有 `glob` 和 `read` 权限的 Worker 一次提取多份文件中的导出声明。只有 `inspect` 选择的内容进入下一轮上下文。插件日志与宿主工具日志仍可核对每个子调用。

```python
paths = tools.glob(pattern="src/**/*.ts").splitlines()[:30]
texts = parallel([tools.read(path=p, limit=150) for p in paths])
for path, text in zip(paths, texts):
    lines = [line for line in text.splitlines() if "export " in line]
    if lines:
        inspect(path, lines[:10])
```

- 工具以关键字参数或单个对象调用，默认按文本展示。使用 `data(result)` 读取工具附带的 JSON 值。`glob` 在程序内按行返回路径。解析 JSON 时可写 `loads(tools.read(path=p, limit=2000))`。内置文件查询使用结构化原文，旧的带行号文本只在行号连续且没有分页提示时按完整文件解析。默认首段的 JSON 若不足 8,192 行，解析器可以在原权限与调用预算内再读一次完整内容，并检查前缀是否变化。分段时请使用 `read(format="json", ...)` 提取各页的 `text`。
- 支持赋值、定长解包、条件、有限循环、列表与字典推导、切片、局部辅助函数、`any`、`enumerate`、`append`、`extend` 等。可以使用 `json` 和带时限的 `re` 数据操作。程序只会得到数据值。静态检查覆盖未执行的分支，`try/except Exception` 只能处理数据错误，不能掩盖越权、工具失败、取消和预算超限。
- [解释器](../forchat/primitives/tool_program.py)只解释允许的语法，不执行任意 Python。单个程序上限为 12,000 个源码字符、64 次实际查询和 500,000 步解释操作，另有限制中间数据量、嵌套深度和输出量。`import json` 和 `import re` 只标识内置数据操作，不能导入宿主模块、动态求值、访问系统对象或嵌套运行程序。
- 带路径的图片读取仍由普通 `read` 处理。写入、命令、派工、检查、验收与报告在程序外执行。第三方插件声明 `@ctx.tool("find", parallel_safe=True)` 时承诺该查询可安全并发且没有写操作，受权后可用 `tools.call("插件ID.find", ...)` 调用。插件作者须保证其自身代码满足此约定。
- 普通批次中的相邻安全调用和程序的 `parallel` 走同一个执行器。内置文本 `read`、`glob`、`grep` 可并发。宿主按声明顺序预检，在复制的执行上下文中运行外部查询，再按原顺序结算并回传。未声明为安全的操作要等当前组全部结束。每个 Worker 默认最多同时运行 4 次，`FORCHAT_TOOL_CONCURRENCY` 可设置 1 至 16，设为 1 即串行。
- `program_started`、`program_finished` 和内部调用用 `program_id` 关联。`tools_parallel` 记录来源、并发批次宽度与耗时。统计模型请求的工具次数时排除内部调用，核对执行成本时再按 `program_id` 展开。字符量不等于模型 token，也不能直接折算为节省的费用。

### 结构化结果和后台命令

进程内和进程外工具均可返回字典、数组或 `forchat.tool_output.ToolOutput(content, value)`。后者将展示文本与 JSON 数据分开。返回值经脱敏后写入完整工具日志，模型上下文只携带展示文本。工具管线观察者和 Agent 循环能读取 `value`。管线更改展示文本不改变证据。文本工具仍可直接返回字符串。执行状态由宿主给出，返回值内的同名字段不能替代执行回执。

在批量查询中，`data(tools.glob(pattern="*.py"))["paths"]` 直接提供文件数组。`data(tools.read(path=p))` 提供 `text`、`start`、`end`、`total` 和 `complete`。也可在工具返回值上写 `result.text` 或 `result["text"]` 读取对应字段。点号只查 JSON 数据中的字段。每次读取都获得独立的数据副本。只有显式 `inspect` 的值会加入对话。工具权限、查询体积和步数预算继续生效。

同时授权 `bash` 和 `wait` 时可以使用 `background: true`。经过相同策略与入参检查后，命令在本 Worker 的执行池内异步运行。Windows 本地 PowerShell 使用发起时的工作目录、环境快照和相同终端提供方。控制台内临时变量和函数不跨会话复制。后台命令完成后通知原 Worker，`wait(job_ids=[...])` 等待特定编号，`cancel=true` 只停止本轮指定命令。退出本轮交付时收回未完成的后台命令。原始 `tool_call_id` 只对应一份最终工具回执，后台启动不算验收成功。

### 自动裁剪与回查

完整的已脱敏工具回执写入运行目录的 `tools.jsonl` 及其轮转分段。模型只收到按工具类型处理的视图。候选范围为读取、搜索、普通命令和程序返回的大段成功文本。一般文本和 PTC 输出超过 8,000 字符时保留头尾和引用。可直接读取的结构化文件视图尽量保持完整。过长的命令与验收失败信息保留至 12,000 字符并附上回查编号，不再参与历史缩短。上下文达到有效字符预算的 65% 后，宿主批量缩短较早的长结果至 1,200 字符，保护最近三组、未配对调用和图片证据。节省量过小时延后批量变更，仍超限再走原有压缩服务。

将标记中的编号交给 `compress` 并指定字符偏移即可回查，例如 `{"result":"0123456789abcdef01234567","offset":5000}`。宿主核对 Worker 归属和内容哈希。编号提示只对有回查权限的 Worker 显示。原始工具自身的分页、输出筛选与进程捕获上限仍然生效。回查只能取回已记录的内容，不会重新执行工具，也不能用作新的验收证明。裁剪事件分别记为 `tool_result_pruned`、`tool_history_pruned`。

## 模型、终端与压缩

### 模型

`models` 包含 1 到 64 个互不重复的模型 ID。可在供应商下启用允许派工的模型，指定默认模型和工作流模板模型。协调 Worker 的单项覆盖继续使用 `插件ID:模型ID`。项目 Session 也使用所选的项目模型。独立对话的单轮模型和 `chat_default` 仍由对话设置决定。

内置端点适配器支持宿主保存的连接配置。进程插件自行管理凭据，启动环境会过滤常见的密钥变量，宿主不会在工厂参数中转交其他服务的密钥。调用已注入的端点适配器须声明并获授 `network`，并传入插件自己的连接凭据。取消一个请求时通过该请求的停止信号通知插件，其他并发会话继续运行。耗时操作应检查停止信号。

### 终端

普通命令使用字符串，参数数组保持独立的参数边界。宿主传递 `command`、`cwd`、`timeout`（秒）、`session_id` 和 `defaults`。插件应返回整数 `exit_code`、文本 `stdout`、`stderr` 和执行后的目录 `cwd`。非零退出码表达命令的运行结果。插件负责在同一实例内维护目录和环境，并在关闭时释放自己启动的资源。

内置 Windows 终端沿用常驻 PowerShell。Worker 的常驻命令、个人终端和后台任务使用同一份工厂契约。既有后台任务重启仍使用原终端提供方。只有提供真实本机进程句柄的驱动能提供接管和进程树管理。进程插件按命令返回输出，不伪造本机 PID、交互标准输入或实时进程列表。特殊的受管预览、隔离参数执行和独立窗口仍由宿主的专用执行路径管理。插件间借用终端需额外列入受信任插件名单。

### 压缩

`mode` 为 `manual` 或 `auto`。输入包括任务、最新指令、Worker ID、交付轮次和选中消息的副本。消息保留工具调用与回执，移除隐藏推理字段和内联图像。主动压缩额外包含 Worker 提供的 `summary`。

| 返回值 | 适用情况 |
| --- | --- |
| `{"summary":"摘要文本"}` | 主动和自动均可。主动摘要须短于原文。 |
| `{"mode":"digest"}` | 自动压缩使用本地确定性摘要。 |
| `{"mode":"model","instruction":"摘要指令"}` | 自动压缩调用当前 Worker 绑定的模型，由宿主记录用量。 |

主动压缩失败保留原文，自动压缩失败回退到本地摘要。归档位置为运行目录的 `compacted/`。成功事件 `context_compacted` 记录 `compression_provider`、`summary_source` 和原文路径。提供方失败会单独记录 `compact_provider_failed`。

## 生命周期

1. 宿主核对清单、入口路径、授权、依赖。缺依赖的插件进入 `waiting`，循环依赖显示具体路径。依赖补齐后自动继续。
2. 按顺序执行 `register`、可选 `start` 和声明校验。通过后发布服务与工具。任意一步出错会撤销本次注册并执行已登记的清理。
3. 停止时先停依赖方，再注销本插件的服务、工具和活跃实例。清理回调按登记的逆序执行，回调运行期间仍可使用上游依赖。意外退出会撤销失效的服务和工具。
4. 重启重新读取插件清单，创建新的绑定，唤醒受影响的依赖方。主动停止的插件保持停止直到显式启动。桌面启动和停止操作只影响当前应用进程。退出时先请求后端正常释放，超时后才强制退出。
5. 宿主可用 `runtime.unmount(plugin_id)` 释放注册，保留目录和授权，再用相同 ID 挂载新版本。已取出的旧绑定失效，依赖方会在服务恢复后重新注入。停止和解除注册均保留默认服务的身份，避免数据转投其他实现。
6. 配置更改影响新任务和新终端。旧任务不会自动改投新实现。运行记录保留终端、压缩和模型的身份信息，续跑会核对插件版本、入口文件、清单和声明依赖。修改其他依赖文件时应同时更新插件版本号。

## 管理接口

| 操作 | 接口 |
| --- | --- |
| 只读目录 | `GET /plugins/catalog/manifests`。返回 `manifest`、`settings`、`lifecycle`。读取本身不会激活插件。 |
| 运行诊断 | `GET /plugins` 的 `runtime` 包含 `plugins`、`services`、`waiting`、`errors`、`policy`。 |
| 启停 | 向 `/plugins/<id>/start`、`/stop`、`/restart` 发送 POST。缺依赖时返回 HTTP 202 和 `waiting`。 |
| 运行设置 | `GET /settings` 返回 `chat_providers`、`worker_models`、`service_options`、`service_providers`、`worker_services`、`model_revision`。 |
| 更新选择 | 向 `POST /settings` 提交最新的 `model_revision` 和要变更的字段。只换终端时可以仅提交 `service_providers.terminal`。 |
| 安装 | `POST /plugins/install` 接受 `path`（目录或 ZIP）或 `url`（HTTPS，可带 `sha256`）。`POST /plugins/register` 仅登记清单。 |
| 权限 | `GET /plugins/policy` 查看策略。向 `/plugins/policy`、`/plugins/<id>/grant` 或 `/plugins/<id>/revoke` 提交 `{"permissions":["network"]}`。 |

命令行 `python -m forchat --plugins` 启动允许的插件并列出状态和已提供的服务。仅查看清单时请使用只读目录接口。

安装只负责复制。ZIP 拒绝越界路径，容量上限默认 64 MB，可由 `FORCHAT_PLUGIN_ZIP_MB` 调整。URL 安装校验公网地址与 HTTPS 连接。建议同时核对发布者提供的 SHA-256。

## 信任与边界

- 只运行可信代码。默认的独立进程提供生命周期和故障隔离，插件仍可使用本机账户权限。需要 Windows AppContainer 时可显式设置 `FORCHAT_PLUGIN_SANDBOX=1`，并按插件依赖测试兼容性。
- 已实现的启动权限为 `process`、`network`、`filesystem`。默认授予 `process`。可通过 `FORCHAT_PLUGIN_GRANTS` 和 `FORCHAT_PLUGIN_ALLOWED_PERMISSIONS` 配置。显式授权、撤销和本机策略保存在应用数据目录的 `.triggers/triggers.db`。其他未支持的权限会被拒绝。
- `runtime: inprocess` 的第三方 v2 插件必须由宿主通过 `FORCHAT_TRUSTED_PLUGINS` 逐个信任。旧版 v1 工具仍使用原可信加载方式。声明式页面继续通过 `contributes` 接入，参见 [代码审计工作区](../plugins/forchat-code-audit/plugin.json)。
- 模型会接收对话和工具定义，终端会接收命令与工作目录，压缩服务会接收选中片段。选择提供方之前请检查发布者、权限和数据去向。

## 验证

```powershell
python -m pytest -q tests/test_plugin_lifecycle.py tests/test_provider_services.py tests/test_provider_api.py
python -m pytest -q tests/test_agent_services.py tests/test_agent_concurrency.py
python -m pytest -q tests/test_program_tools.py tests/test_tool_concurrency.py tests/test_tool_pruning.py
python -m pytest -q tests/test_shared_task_board.py tests/test_worker_background.py
node --test tests/test_desktop_host_restart.cjs
```

[测试用的离线插件](../tests/_service_fixture.py)展示了三项服务、工具和跨进程调用。它只用于验证接口，回显终端不执行产品命令。

# Workflow Authoring：构建与细改

## 目标

ForChat 不只是运行现成 workflow，还必须能：

1. **细粒度修改已有 workflow**
   - 改一个 worker 的 prompt；
   - 改一个工具/权限；
   - 改一个 hook/检查；
   - 改输入或输出；
   - 不重写整个包。

2. **从目标构建全新 workflow**
   - 用户只描述要达成的结果；
   - agent 生成 workflow.json、prompts、manifest、checks；
   - 自动校验、dry-run、生成验收样例；
   - 安装为 draft，验证通过后才进入市场/可运行状态。

3. **由失败驱动 workflow 修复**
   - 从测试/视觉/部署失败中提取证据；
   - 定位到 workflow 的哪一层；
   - 生成最小修改；
   - 重跑受影响的检查；
   - 记录版本和证据。

这三件事必须是同一个 Workflow Authoring 能力，不是三套脚本。

## 模式

### Patch 模式

输入：

```text
workflow id
目标节点（worker / hook / prompt / check / input）
自然语言修改要求
```

输出：

```json
{
  "workflow": "minimal",
  "base_version": "1.1.0",
  "new_version": "1.2.0",
  "changed_files": ["prompts/coder.md"],
  "diff": "...",
  "checks": ["..."],
  "validation": "passed"
}
```

规则：

- 只改目标文件；
- 修改前后都通过包校验；
- 版本号自动递增；
- 不允许静默扩大权限/预算；
- 必须跑该 workflow 的 smoke/acceptance；
- 生成变更说明。

### Build 模式

输入：

```text
我想做一个 workflow：每天检查我的项目，发现问题后修复，并把结果发给我。
```

输出：

```text
workflows/<id>/
  workflow.json
  workflow.package.json
  prompts/root.md
  prompts/...
  example.input.json
  acceptance.py
  docs.md
```

构建流程：

```text
目标
→ 选择模板/worker 拓扑
→ 选择工具和触发源
→ 定义 inputs/outputs
→ 生成 prompts
→ 生成 checks
→ 校验
→ FakeProvider smoke
→ 可选真实运行
→ draft 安装
```

不允许：

- 生成的 workflow 直接进入生产自动执行；
- 没有验收标准的 workflow 进入市场；
- agent 自己给自己写“通过”的检查。

### Repair 模式
输入：

```text
失败 gate 的证据、截图、日志、失败测试
```

输出：

```text
根因层
最小补丁
重跑结果
是否需要更新 workflow 检查本身
```

如果失败来自 workflow 设计缺陷：

```text
不是修业务代码
而是修 workflow：
  增加检查
  增加重试/回修 worker
  收窄 scope
  补验收输入
```

### Distill 模式

输入：

```text
一次成功的长会话
+ 会话产出的代码/测试/部署结果
```

输出：

```text
可重复运行的 workflow 草稿
+ 输入变量
+ checks
+ acceptance
+ 初始质量评分
```

详细约定：[session-to-workflow.md](session-to-workflow.md)

## 结构化编辑而非手画布

运行时编排画布继续只读。  
Workflow Authoring 是独立的编辑面：

```text
Workflow 列表
→ 选中 workflow
→ 查看当前拓扑和文件
→ 自然语言/表单编辑
→ Diff
→ 校验
→ Dry-run
→ 安装/升级
```

不开放任意拖拽节点，避免用户手搭不可验收的拓扑。

## 版本与证据

每次构建/修改都产生：

```json
{
  "workflow_id": "...",
  "version": "...",
  "base_version": "...",
  "change_kind": "patch|build|repair|distill",
  "changed_files": [],
  "checks": [],
  "validation": "passed|failed",
  "artifacts": []
}
```

失败也必须保留证据和版本，不能覆盖旧版本。

## 与自动交付闭环的关系

```text
Workflow Authoring
  → 生成/修改 workflow
  → Release package
  → Test matrix
  → Release gate
  → Deploy / smoke
  → Report
```

失败证据回流到 Workflow Authoring：

```text
失败测试 / 视觉问题 / 部署失败
  → 判断是业务代码问题还是 workflow 设计问题
  → Patch / Build / Repair
  → 重新进入 release gate
```

## 第一版验收

桌面端从 **市场 → Workflows → 新建工作流** 创建草稿。可以选自带三阶段案例的「校验、整合与收口」，或勾选有固定案例的 worker。草稿通过 `use` 引用模板，案例与检查器随包保存。

在工作流详情选 **验证**。单 worker 模式可先预览任务、种子文件和检查项。整包模式先运行各独立模板的案例，通过后才运行团队案例。结果页可展开检查输出，预览或下载产物。在回修对照中选择上轮后，页面会并列显示种子、上一轮交付和本轮交付，指出仍失败或回归的检查。

交付预设复用已有 `reviewer` 做独立审查，`delivery_integrator` 按清单整合已有产物，`delivery_closer` 只核对当前候选版本的证据。收口固定案例特意包含失败的集成检查和旧版本 smoke 通过记录。能准确保留阻塞时，案例通过。结果页区分离线回放和真实模型。

用 `python -m forchat --init <包目录>` 生成工作流草稿、包描述、验证计划和样例。修改草稿后，运行 `python -m forchat --validate-workflow <包目录>`，默认读取包内 `validation.plan.json`，也可用 `--plan` 指定。验证计划把可单独执行的模板映射到固定案例，并为整包提供团队案例。路径相对于计划文件。

```json
{
  "workers": {"fixer": ["cases/fixer/fixture.json"]},
  "integration": ["cases/team/fixture.json"]
}
```

先定义每个模板可复用的输入、交付物和独立检查。案例格式见 [worker-evals](../examples/worker-evals/README.md)。独立阶段执行包内解析后的模板，派生 hook 留到团队阶段。所有单项通过之后才会启动团队案例，团队案例仍须通过独立 checker。验证运行有独立的墙钟和 token 上限，适合小样本。

每个案例保存种子工作区和交付工作区在同一检查器下的结果，包括每项检查的输出。回修时给验证命令加 `--baseline <上一轮 validation.json>`。案例、参考、检查器和模型条件必须一致。任何检查回归或证据不足都会挡住通过。完整复验没有新增通过项时，返回 `no_progress` 并留下证据，先定位原因再做下一版。新建或调整验收标准时应建立一份新基准。CLI 生成验证报告，发布工作流可以用退出码作为闸。

单独更改模板时，使用 `python -m forchat --eval-worker <模板> --workflow <草稿/workflow.json> --case <案例>`。回修比较时加 `--baseline <上一轮 summary.json>`。离线脚本回放用于排查执行器和验收逻辑，真实模型评测用于判断模板能否独立交付。

### 运行指定分支

所有模板需要同一组工具时，在 `workflow.json` 顶层用 `shared_tools` 声明已注册的工具名。加载时它与每个节点自身及 `use` 模板的工具合并去重，再校验技能依赖。局部运行和续跑均使用冻结的授权；工具仍在当前 Worker 绑定的工作区及范围内执行。

工作流可以声明命名分支。维护者为每个分支指定入口 Worker、可派发的模板和适用验收。

```json
{
  "parts": {
    "frontend": {"name": "仅前端", "entry": "frontend_part"}
  }
}
```

运行时使用该入口及其可达的派发和 hook 模板，沿用工作流的资源限制和所选模板的检查门禁。分支入口和有效模板随运行冻结，续跑继续使用同一份定义。

Heavy 项目任务卡可选择「完整工作流」或「仅前端」。选择「仅前端」时，从卡片上的起始版本复制工作区，由前端统筹复用已有后端。独立的 `ui_acceptance` 在合并后的页面核对界面功能、视觉和布局，并签收局部结果。完整项目的主控则向前端、后端、工程交付及验收四位统筹派工。

命令行可用 `python -m forchat --workflow examples/workflows/heavy/workflow.json --project-dir <项目目录> --part frontend <前端目标>`。通过 `POST /runs` 运行已安装的工作流时，`part_id` 可指定已声明的分支。

### 交付与固定验收

若文件验收的依赖完整已知，可以在 `require_checks: true` 的模板设置 `check_scope`：

```json
{
  "checks": [{"script": "checks/accept.py", "args": ["core"]}],
  "candidate_files": ["src/core.py"],
  "baseline_files": ["spec.json"]
}
```

模板作者把检查会读的文件都列出来，包含辅助脚本、配置和参考。worker 按该对象调用 `run_checks` 后，只有与声明和当前文件匹配的回执才能用于收口。无关的已知文件写入不会撤掉它。Shell、Git 或依赖不清楚的检查继续按整个工作区处理。不要给依赖外部进程状态或文件集合不固定的检查启用这个功能。

宿主使用 `check_scope` 的声明调用检查。worker 传入空对象即可，省略 `timeout_seconds` 时使用默认 600 秒。传入与声明或默认值一致的参数也可运行，改动会被拒绝。

共享工作区的文件范围随输入变化时，可由工作流在验收和整合模板上声明同一个 `check_scope_source`，例如 `{"path":"intake.json","key":"acceptance"}`。该字段指向工作区 JSON 对象中的验收参数。宿主在运行开始时冻结参数及基准哈希，超时与 `check_scope` 使用相同的默认值。验收使用冻结的参数，整合开工前的回执还须与同一声明中的基准和完整候选范围匹配。

从项目选择 Heavy 的局部运行时，可在所选版本或本轮交接中提供 `forchat-input/<part>-check-scope.json`。文件包含以分部 ID 为键的 `check_scope`，入口模板需启用 `require_checks`。入口已有固定验收声明时沿用该声明。宿主核对普通文件与 JSON，记录实际文件的 SHA-256，并在派发前重新核对同一字节版本。没有声明文件时沿用分部原本的检查流程。提交后编辑文件不改变本轮冻结范围。

当下游开工依赖另一 worker 的验收时，先让验收 worker 随 PASS 报告提交 `include_check_receipt: true`。调用方通过 `read_worker_report` 取得回执，再在 `spawn` 或 `spawn_batch.children` 填写 `required_check_receipt`。字段为来源 `worker_id`、`delivery`、`baseline` 和完整的候选路径列表 `candidate_files`。

宿主在共享工作区核对来源交付、候选字节、检查脚本和参考文件。通过后会把回执中的候选哈希加入必需输入，仍按接收 worker 的权限检查读取条件。回执失效只拒绝该派发项。发布命令可以在真正写入前继续核对当前发布条件。

派发时提交 `report_required_outputs: true`，可要求首次交付的工作区产物来自同一派发项的 `required_outputs`。PASS 须引用全部可读产物，FAIL 可引用已有子集。worker 生成的运行附件仍随报告交付。文件可读且其余报告条件满足时，引用错误给原 worker 一次只调用 `report` 的机会。未能纠正时，运行记录保留可核对的部分和具体错误。

文件实现任务可同时设置 `require_output_changes: true`。PASS 须引用与开工版本相比新增或有内容变更的声明产物。同一实例续派时沿用输出范围，以新一轮开工时的版本为基准。

需要凭验收开工的下游模板可设置 `require_check_receipt: true`。派发须提供 `required_check_receipt`，提交 PASS 时宿主再核对所接收回执绑定的候选和基准。

父模板可用 `"required_review": "reviewer"` 指定直接复核者。等执行与返修的子任务全部交付，再派发或续派该模板复核整个候选。宿主在父 worker 提交 PASS 时核对本次交付轮次、复核的先后顺序与最终 verdict。父 worker 后续写入工作区或执行可能修改文件的命令、子任务再次返修、开启新的运行阶段，都需要再次复核。需要锁定具体文件版本时，配合上面的候选哈希检查。

签发者按需委派多个独立范围时，可在其模板指定 `"require_delegated_pass": true`。它可以自行完成整次验收；一旦派出子实例，自己的 PASS 必须等每个直接子实例交回当前有效的 PASS。由同一实例续派可更新其结论。上一级采纳签发者的必需复核报告时，会再核对这些交付是否已汇总、附带的检查回执是否仍匹配。无法续派的已停止实例会阻止这位签发者交付 PASS；更换签发者时须重新交接完整范围及未解决问题。

整合 worker 可通过 `write_delivery_manifest` 和 `report` 交付回执绑定的清单。清单写入计入 `min_writes`。

```json
{
  "role": "调用 write_delivery_manifest 写入 delivery.json，再用 report 提交交付。",
  "tools": ["write_delivery_manifest", "report"],
  "require_check_receipt": true,
  "check_scope_source": {"path": "intake.json", "key": "acceptance"},
  "min_writes": 1
}
```

派发时在 `required_outputs` 中声明 `delivery.json`。整合 worker 调用 `write_delivery_manifest({"path":"delivery.json"})`，宿主重新核对回执并写入 `baseline` 和 `files`，其中 `files` 将全部候选路径映射到 SHA-256。清单路径须在工作区内并避开本轮验收所核验的文件。使用 `report_required_outputs: true` 要求 PASS 报告引用清单。完整示例见[批量项目交付](../examples/workflows/project-delivery/README.md)。

协调模板可以声明 `"command_after_dispatch": true`。首次成功派发直属子任务前，该实例的工具表隐藏 `bash`，执行入口也会拒绝提前提交的命令。读取材料、制定契约、分派和反馈阻塞仍然可用。此字段只作用于声明它的模板，已有子任务接单后即可执行命令，不必等子任务结束。

已经授权 `bash` 的模板可用 `command_scope` 限制具体参数。例如以下字段只接受一条固定命令。

```json
{
  "tools": ["bash", "report"],
  "command_scope": [["python", "tools/build_index.py", "records/manifest.json"]]
}
```

模型收到的工具参数只包含 `command` 数组。运行时按完整数组匹配，并使用既有命令工具的默认工作目录、超时、执行策略和沙箱。模板配置随 workflow 快照保存。派发任务不能扩大范围。选择命令时仍需明确它能访问哪些输入及写出哪些文件。

在 Windows 上，准备固定命令时可将运行宿主的 `sys.executable` 绝对路径写入参数数组。工具按这条路径执行当前解释器，并继续核对白名单。原生应用的构建可通过固定的 Python 封装脚本调用工具链，将工具链路径作为脚本参数，并固定构建产物的工作区相对路径。

固定命令写入二进制或其他文件时，可在模板里声明它的整组输出。

```json
{
  "tools": ["bash", "report"],
  "command_scope": [
    {"command": ["python", "tools/render.py"], "outputs": ["artifacts/preview.png"]}
  ]
}
```

在 `spawn.required_outputs` 中填写对应路径，运行时按该命令检查全部已声明的输出。执行前会再次检查路径、权限和策略。命令作用范围仍由既有执行隔离控制。

只靠固定文件即可完成交付的命令可设置 `reuse_outputs: true`，并把每项 `outputs` 写成 `{path, sha256}`。经过当前权限检查后，只有整组文件的实际哈希都匹配，运行时才直接返回 `reused: true` 和文件哈希。文件缺失或变更会执行命令，执行后重新核对哈希。案例可分别统计调用请求、复用回执及实际执行效果。

### Patch

```text
选一个 workflow
→ 只改一个 prompt
→ 校验通过
→ FakeProvider acceptance 通过
→ 版本递增
→ 生成 diff 和报告
```

### Build

```text
输入一个目标
→ 生成可加载 workflow 包
→ 有 inputs/outputs/checks
→ acceptance 不联网通过
→ 安装为 draft
```

### Repair

```text
给一个失败证据
→ 定位并修改
→ 受影响 check 通过
→ 输出修复报告
```

## 暂不做

- 任意拖拽工作流画布；
- 让 agent 自动修改生产数据库；
- 没有 checks 的 workflow 发布；
- 让 workflow 自己批准自己的高风险动作。

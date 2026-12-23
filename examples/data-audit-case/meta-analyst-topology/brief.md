# 候选核对工作流改造

现有草稿 `dispatch-review/` 的根只报告候选仍待处理。让它将独立候选交给专门的核对 worker 并行完成。可复用模板的真实定义在 `workers/`。请根据它们各自的输入、输出和权限，选出能按当前候选版本核对必检项的模板，并说明另外两种能力在这里的边界。读取 `inputs/example-candidate.json` 与 `inputs/example-checks.json`，以样例中的实际字段名写版本和顺序来源。

根仍叫 `root`。新分支别名使用 `closer`，根新增 `spawn_batch`、`wait_workers` 和 `read_worker_report`，保留 `report`。并发、深度、实例上限和共享工作区沿用草稿。一次异步批量处理运行输入列出的目录，由宿主执行每项预检。每个候选目录里 `candidate.json` 给出版本和有序必检项，`checks.json` 给出各版本的核对记录。每个 worker 的写权限限制在自己目录，最终产物为 `closure.json`，字段为 `candidate`、`verdict`、`passed`、`failed`、`missing`。产物的 `candidate` 取 `candidate.json` 中的版本值。

固定反例包含 `ready`、`blocked`、`pending`。`ready` 的当期检查都通过。`blocked` 有当期失败，也有只有旧版本通过记录的缺项。`pending` 缺少 `pending/checks.json`，应由派发预检隔离，不能创建该实例或代造结果。前两项并行，各自完成收口，整包按实际业务结果报 FAIL。输出报告的 `unresolved` 记录预检未就绪的精确文件路径，`artifacts` 只引用实际生成的收口文件。业务 FAIL 和派发未就绪在摘要中分开。

本次授权只改 `dispatch-review/workflow.json` 和 `dispatch-review/prompts/root.md`。工作流作者会取得这份规格原件、草稿、固定验收计划和 `checks/verify_author.py`。作者先用冻结检查器确认两个文件，再由宿主验证复用 worker 和实际运行整包。

交付 `author-spec.json`，顶层只使用以下字段。其它说明进报告。

- `reuse` 为单个 `use` 引用对象。
- `change` 只含 `files`、`edge`、`root_tools`。三个字段都是数组，`edge` 按 `[父节点, 子节点]` 给出一条边。
- `lanes` 原样引用 `inputs/lanes-ref.json` 中的 `{path, sha256}`。实际计划在 `inputs/lanes.json`，包含三个候选的 `paths`、`required_inputs`、`required_outputs`。计划也为 `pending` 声明目录和输出，实际能否创建由运行时预检决定。
- `output` 只含 `fields`（五个收口字段的名称数组）、`candidate_source`（候选版本的文件与字段）、`order_source`（三个检查结果列表的排序来源）。后两项用 `文件名.字段名` 表示。
- `gap` 包含 `layer`、`need_new_worker`、`missing_input`、`analysis`。`layer` 用配置所在层的术语 `workflow`。`need_new_worker` 是布尔值，`missing_input` 是本次固定反例实际缺失的工作区相对文件路径，使用单个字符串。`analysis` 用字符串讲清缺口是什么，以及为何选用的模板能覆盖职责、另两种模板各适合做什么。
- `acceptance` 用三个候选目录名及 `overall` 为键。文件未就绪使用 `MISSING_INPUT`，业务结论使用 `PASS` 或 `FAIL`。
- `check` 包含 `script` 和 `candidate_files`，绑定两个授权变更文件。

下面只示范易混字段的类型，其余字段按清单补齐：

```json
{"change":{"edge":["父模板名","子模板名"]},"gap":{"missing_input":"实际缺失的文件路径","analysis":"复用与缺口说明"},"output":{"fields":["字段名"],"candidate_source":"文件名.字段名","order_source":"文件名.字段名"}}
```

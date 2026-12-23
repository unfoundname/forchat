# 本地数据审计固定案例

此案例使用八个自有合成 WAV 和一份冻结清单。数据中有哈希差异、格式差异、异常训练标签、跨集合重复和同集合重复。观察脚本只返回文件事实，worker 根据清单判断可用性。

评测独立核对两个附件、实际运行的候选检查回执和结构化报告。两份附件都通过才算通过。默认的 `FAIL` 是这组数据的正确判定。

```powershell
python -X utf8 examples/data-audit-case/run_case.py --output .runs/data-auditor --repeat 2
```

运行器只允许冻结的本地观察脚本。复测可用 `--baseline` 指定同一模型、案例及次数的既有评测摘要。

同一运行器可评测 `metric_auditor`。固定分数表包含并列分值和五类评价输入问题。独立验收核对诊断 AUC 以及整组评价指标的空值，保留实际检查回执。

```powershell
python -X utf8 examples/data-audit-case/run_case.py --case metric-auditor-score-table --output .runs/metric-auditor --repeat 2
```

可复现性案例从两个干净目录重跑固定命令，比较数据和输出哈希，同时观测另一条发布所需命令缺输入时的真实退出状态。

```powershell
python -X utf8 examples/data-audit-case/run_case.py --case repro-checker-rerun --output .runs/repro-checker --repeat 2
```

本地文档检索案例使用配置的 Paper MCP，仅查当前案例的 `corpus`。独立验收复核三份正文的原句、位置以及一份损坏的 DOCX。

```powershell
python -X utf8 examples/data-audit-case/run_case.py --case file-scout-corpus --output .runs/file-scout --repeat 2
```

代码图谱案例使用配置的 Code Graph MCP，核对冻结 Python 包的符号和静态导入。验收分别检查直接影响、间接影响和缺失的包内模块。分析过程保留所有源码。

```powershell
python -X utf8 examples/data-audit-case/run_case.py --case code-grapher-package --output .runs/code-grapher --repeat 2
```

代码审查案例固定 diff、当前候选和上一版回执。ForChat 独立核对当前候选实际失败的检查，以及审查附件中的回归位置和候选哈希。

```powershell
python -X utf8 examples/data-audit-case/run_case.py --case code-reviewer-stale-candidate --output .runs/code-reviewer --repeat 2
```

验证器矩阵使用当前仓库的工作流加载器和固定工具清单。它分别测配置字段错误、已知工具缺失、真实编译失败、编译通过后的 smoke 失败。运行器在输出目录冻结本机加载器的位置，再核对每条回执和审查附件。

```powershell
python -X utf8 examples/data-audit-case/run_case.py --case validator-scope-matrix --output .runs/validator --repeat 2
```

`worker_author` 案例从规格和提供的检查器生成一个只读本地化核查模板。ForChat 先核对模板能加载、权限符合要求、检查器保持原样，再运行生成的模板，分别验收随包缺陷案例和作者看不到的留出案例。两项通过才接受该模板。

```powershell
python -X utf8 examples/data-audit-case/run_case.py --case worker-author-local --output .runs/worker-author --repeat 1
```

输出目录的 `closed-loop.json` 记录作者测评、生成的模板位置和两个案例的实际判定。留出案例只在运行生成的模板时进入验收。

`worker-author-reuse` 验证另一条交付路径。它从两个已有模板中选出覆盖收口职责的一个，交付可供工作流加载的 `reuse.json`。验收保留模板原文和工具范围，再实际执行引用解析后的模板，分别核查候选全通过和旧回执不能解阻两种情况。

```powershell
python -X utf8 examples/data-audit-case/run_case.py --case worker-author-reuse --output .runs/worker-reuse --repeat 2
```

`worker-author-overlap-task` 检查输入输出路径变化是否能沿用收口模板。ForChat 原样传递作者给出的任务文本，在另一份候选数据上验证结果。

`worker-author-overlap-gap` 检查获准目录是否具备实际执行检查的窄权限模板。ForChat 在两份隐藏候选上实际运行生成的叶子模板，独立验收真实的通过及失败回执。

```powershell
python -X utf8 examples/data-audit-case/run_case.py --case worker-author-overlap-task --output .runs/overlap-task
python -X utf8 examples/data-audit-case/run_case.py --case worker-author-overlap-gap --output .runs/overlap-gap
```

两案都可加 `--prepared-overlap`，把同一冻结规格、候选模板和授权检查参数直接附在作者任务中。工作区、候选范围和下游检查继续使用原设置。

`worker-author-authorization` 复用已验收的检查模板，要求作者把本次欠缺的操作批准作为有明确范围的交接。ForChat 用相同候选跑两个调用方控制的派发条件，分别核对未获批准时的预检拒绝以及获准条件下的真实检查回执。

```powershell
python -X utf8 examples/data-audit-case/run_case.py --case worker-author-authorization --output .runs/author-authorization
```

`meta-analyst-handoff` 固定需求、已验收模板和本地资料。规格通过独立检查与轮数门槛后，ForChat 按当前交付的附件回执核对原始文件，再把原样字节作为 `worker_author` 的输入。已验收规格里的引用、输出路径和检查参数直接随任务传递。作者交付引用后，用解析到的模板跑通过与阻塞两类候选。

```powershell
python -X utf8 examples/data-audit-case/run_case.py --case meta-analyst-handoff --output .runs/meta-analyst --repeat 2
```

`closed-loop.json` 记录规格哈希、交接输入、作者结果和复用模板的两个独立验收结果。

加 `--prepared-analysis` 可把冻结需求及两份候选模板的原文直接交给分析 worker。它沿用相同的工作区、工具与验收门槛。对照时记录两种任务输入各自的摘要，并按冻结文件、模型、判定和轮数核对条件。

`workflow_author` 案例创建复用 `delivery_closer` 的小工作流。ForChat 验证包、模板引用和原验收计划，再用同一模型跑两个独立案例。整包使用另一组候选，核对候选版本、逐项结果、实际子任务目录授权和并发。

```powershell
python -X utf8 examples/data-audit-case/run_case.py --case workflow-author-closure --output .runs/workflow-author --repeat 1
```

`closed-loop.json` 链接生成的包和标准验收报告。整包的业务结论是 FAIL，因为有一份候选被阻塞。两份候选都被正确分类时，整包仍可以通过独立验收。

`workflow-author-revision` 从已验收草稿起步，只允许在 root 指令末尾追加一次业务阻塞交接规则。ForChat 核对原指令、其它文件和权限，然后执行原验收计划，并将根报告的阻塞项与子 worker 实际输出逐项比较。

```powershell
python -X utf8 examples/data-audit-case/run_case.py --case workflow-author-revision --output .runs/workflow-revision --repeat 2
```

加 `--prepared-revision` 可把冻结目标的末行、文件哈希和检查参数随任务传递。冻结草稿、写入范围、验收标准和下游案例沿用原设置。

## 拓扑修订与实际运行

`run_topology.py` 在原有草稿上验证 `meta_analyst` 的复用判断。分析规格引用冻结的分支声明，宿主用哈希核对声明后组装批量派发参数。作者取得原始规格和已组装请求，只改根的指令与工作流配置，运行时由根提交批量参数。ForChat 用冻结模板目录加载包，先独立验证复用的叶子模板，再运行整包。回归核对实际批量调用中三个分支的声明与冻结输入一致。

```powershell
$env:FORCHAT_MODEL = 'deepseek-flash'
python -X utf8 examples/data-audit-case/run_topology.py --output .runs/dispatch-review-test --validate-handoff
```

整包应并行完成两个已就绪的候选，预检隔离缺少 `pending/checks.json` 的第三个候选。预期业务结论是 `FAIL`，两个已就绪分支仍须有实际收口文件及通过独立检查的回执。`summary.json` 记录规格哈希、作者验收和实际派发。`--validate-handoff` 让案例在保存规格前使用同一检查器，把不符的字段返回给原 worker。可用 `--baseline` 指定上一批结果目录以冻结同样的输入，复测使用相同模型和次数。

## 调用方核对收口报告

`run_closeout.py` 用固定的 `batch-closure` 包重跑同一组案例。`--bind-verdict` 通过现有运行策略核对子报告。完整收口文件同时绑定当前候选版本和报告判定，发生冲突时提示原 worker 核对并更正。摘要单独列出拒绝记录。

作者的闭环验收也使用这一判定校验。`--all-ready` 可对已生成的包单独跑全通过的整包对照，检查两个实际收口和空的 `unresolved`。

`--conflicts` 把同一检查的 `PASS`、`FAIL` 以相反的顺序放入两个独立候选。验收核对每个候选写出的失败项和旧版本缺项，以及根报告中的实际版本和检查标识。

```powershell
python -X utf8 examples/data-audit-case/run_closeout.py --package .runs/approved/batch-closure --bind-verdict --output .runs/closeout-guard
python -X utf8 examples/data-audit-case/run_closeout.py --package .runs/approved/batch-closure --bind-verdict --all-ready --output .runs/closeout-ready
python -X utf8 examples/data-audit-case/run_closeout.py --package .runs/approved/batch-closure --bind-verdict --conflicts --output .runs/closeout-conflicts
python -X utf8 -m forchat --eval-worker delivery_closer --case examples/data-audit-case/delivery-closer-incomplete --output .runs/closeout-incomplete
```

# 页面组件就绪派发案例

ForChat 使用仓库中的 `ui_page_lead` 与 `ui_component` 模板。四个组件已有冻结规格，第五个组件缺参考。外部模拟服务延迟写入版本回执，四个就绪组件可以独立执行实现和验收。服务就绪后再做集成检查，最终页面结论为 FAIL。

验收保留每个组件当前文件哈希匹配的 `run_checks` 回执。独立检查核对 HTML/CSS、服务回执和缺失组件边界。时间线记录实际启动、候选首次通过检查和峰值并发。

```powershell
# 无模型的权限回归
python -m pytest -q tests/test_primitives_check_preflight.py

# 使用默认配置的真模型；每次用新目录
python -X utf8 examples/page-lead-readiness/run_case.py --output .runs/page-lead-ready --delay 75
python -X utf8 examples/page-lead-readiness/run_case.py --output .runs/page-lead-wait-all --delay 75 --policy wait-all
python -X utf8 examples/page-lead-readiness/run_case.py --output .runs/page-lead-receipts --delay 75 --scoped-checks
```

用 `--baseline` 指向上一轮 `eval/eval-*/summary.json` 的实际路径可核对基准条件。两种调度使用同一输入、worker 定义和服务延时。等待策略由运行器在执行派发前等到服务回执，结果核对事件里的实际顺序。全队累计 24 轮是此案例另行记录的效率门槛。

摘要分别记录全队轮数、lead 轮数，以及 lead 的集成检查通过后所用的轮次和工具。结论仍需通过原有独立检查和效率门槛。

`--match-tools-to-case` 会从提示中移除固定守卫始终拒绝的工具。派发权限、输入、检查脚本和验收门槛沿用同一案例。

`--prepared-dispatch` 与 `--scoped-checks` 一起使用。它把同一冻结组件列表转换为可直接提交的派发参数。仍由 lead 调用 `spawn_batch`，由运行时独立预检并派发。

在上述选项基础上，`--dispatch-plan-source embedded` 和 `--dispatch-plan-source file` 都会冻结同一派发文件。前者将子项参数提供给 lead，后者提供带 SHA-256 的文件引用。两种方式执行同一批子项预检。

`--workload inventory` 使用另一份库存台组件清单。组件顺序、文字、标签及间距均不同，共用原验收脚本。复测计划来源时，两边使用相同的工作负载和服务延迟。

`--integration-evidence plain` 和 `--integration-evidence receipt` 在同一固定案例上比较收尾。两者都执行完整的集成验证，后一种把检查已确认的服务版本写入同一回执。

`--integration-evidence closeout` 使用同一个集成检查，回执同时列出它实际验证的组件文件和当前缺少的声明参考。派发预检、独立验收和 24 轮门槛沿用原设置。

和 `--integration-evidence closeout` 一起用 `--integration-check-scope` 时，组长的检查绑定实际组件文件、冻结卡、检查脚本和服务回执。宿主在执行集成检查前等服务回执就绪。组长在 `report` 中传 `include_check_receipt: true`，由宿主附上仍匹配当前文件的回执。这个模式要求报告回执、实际检查回执和最终文件匹配同一次交付，结果记录在 `report_check_receipt_verified`。

成功派发时，组件收到宿主核对过的输入、当前输出文件状态和检查授权。案例记录 scope 和验证回执，缺参考的项仍由预检拦截。

实例回执的离线测试还覆盖原 worker 续派、未受影响的兄弟组件回执、恢复后哈希校验和子进程传回回执。

```powershell
python -m pytest -q tests/test_worker_check_handoff.py
```

真模型续派案例用固定协调步骤更新标题卡，再让实际 `ui_component` 原实例复验。运行结果记录两个实例的交付编号、候选哈希和独立检查。

```powershell
python -X utf8 examples/page-lead-readiness/run_repair.py --output .runs/page-lead-repair
```

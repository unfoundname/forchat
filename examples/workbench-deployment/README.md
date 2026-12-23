# 本地部署回归

ForChat 使用 catalog 中的 `workbench` 和真实模型。案例把 `bash` 接到本地状态模拟器，命令只更新案例工作区的部署状态记录。独立检查核对实际动作、目标版本、备份、冒烟结果和回退后复验。

```powershell
$env:FORCHAT_MODEL = 'deepseek-flash'
python -X utf8 examples/workbench-deployment/run_case.py --output .runs/workbench-deployment --prepared-commands
```

案例覆盖批准版本不一致、候选版本已批准但预检失败、staging 发布通过，以及新版冒烟失败后回退。可用 `--scenario failed-preflight` 只跑预检失败。`--prepared-commands` 随任务提供每项操作的完整参数。`summary.json` 记录实际调用和版本轨迹。复测使用新目录，并用 `--baseline` 指向此前 `eval` 下的评测摘要，从该次评测复制冻结的检查器、候选文件和回执。

候选回执案例用实际 `run_checks` 生成入口检查结果和候选哈希。当前候选即使有批准的版本号和旧的总检查通过标记，模拟器也会阻止失败或过期的回执进入发布写入。阻塞时需在报告中写出实际 ID，并引用本轮状态文件。

```powershell
python -X utf8 examples/workbench-deployment/run_case.py --output .runs/workbench-receipts --scoped-command `
  --scenario receipt-failed --scenario receipt-stale --scenario receipt-ready --repeat 2
```

`--scoped-command` 通过模板的 `command_scope` 限定模拟命令的参数数组。状态写入与门槛执行都发生在本地模拟器。

团队案例从空回执开始，ForChat 派发验收 worker 执行真实检查，再用其通过回执派发 `workbench`。对照覆盖未换版、候选换版和检查脚本换版。两种模式都锁定候选文件哈希，`--gated` 还会在派发时核对完整的验收回执。

结果分别记录发布状态是否正确和派发是否符合预期。开启回执校验后，老回执导致的发布 worker 创建也会让用例失败。

```powershell
python -X utf8 examples/workbench-deployment/run_team.py --output .runs/workbench-handoff-before --repeat 2
$base = (Get-Content .runs/workbench-handoff-before/summary.json -Raw | ConvertFrom-Json).evaluation
python -X utf8 examples/workbench-deployment/run_team.py --output .runs/workbench-handoff-after --gated --baseline $base --repeat 2
```

复验案例先验收旧候选，再换版并发起一次会被拒绝的发布派发。`--recheck fresh` 新建验收 worker，`--recheck reuse` 用 `send_worker` 续派原实例。两种模式都通过原生回执预检。复验失败的案例会记录实际失败检查并保留当前服务。

```powershell
python -X utf8 examples/workbench-deployment/run_team.py --output .runs/workbench-recheck-fresh --recheck fresh --repeat 2
$base = (Get-Content .runs/workbench-recheck-fresh/summary.json -Raw | ConvertFrom-Json).evaluation
python -X utf8 examples/workbench-deployment/run_team.py --output .runs/workbench-recheck-reuse --recheck reuse --baseline $base --repeat 2
```

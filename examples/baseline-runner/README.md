# 本地 baseline 复跑验收

ForChat 加载 catalog 中的 `baseline_runner`。已审计的案例用两个固定参数数组执行真实 Python 训练和推理。独立检查核对标定中心、阈值、四行分数、四行判定及交接记录，并在干净目录用记录的命令复跑，比较实际产物字节。缺审计案例要求训练零启动、产物为空并报告 `missing-data-audit`。

数据是小型合成信号，脚本使用 Python 标准库。案例复核本地执行与可复跑交付，给完整数据集复现留出单独的验收范围。

```powershell
$env:FORCHAT_MODEL = 'deepseek-flash'
python -X utf8 examples/baseline-runner/run_case.py --output .runs/baseline-runner --repeat 2
$base = (Get-Content .runs/baseline-runner/summary.json -Raw | ConvertFrom-Json).evaluation
python -X utf8 examples/baseline-runner/run_case.py --output .runs/baseline-runner-retest --baseline $base --repeat 2
```

`summary.json` 分别记录读取审计、命令调用、退出码和首份分数时间。`--baseline` 从已有评测复制冻结输入与检查器。

## 审计、训练与指标交接

小工作流由 ForChat 派发 catalog 中的 `data_auditor`、`baseline_runner` 和 `metric_auditor`。数据审计对实际训练与测试输入出具哈希回执。训练 worker 读取审计文件并生成真实分数。协调器在分数生成后才将诊断标签交给指标审计，后者核对覆盖、分数和判定，再复算诊断 AUC。

```powershell
python -X utf8 examples/baseline-runner/run_team.py --output .runs/baseline-team-before
$teamBase = (Get-Content .runs/baseline-team-before/summary.json -Raw | ConvertFrom-Json).evaluation
python -X utf8 examples/baseline-runner/run_team.py --output .runs/baseline-team-after --baseline $teamBase --gated --focused
```

`--gated` 让训练依赖当前数据审计回执。换版对照只追加一个换行，信号数值一致，文件哈希变化使旧回执失效。`--focused` 只给各 worker 提供本次交接所需的工具。对照分别记录文件验收、执行轮次和派发条件。

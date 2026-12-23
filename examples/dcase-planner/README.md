# 固定实验计划验收

本地案例从已通过的 `baseline-team` 运行读取合成数据、基线文件和审计证据。ForChat 的 `dcase_planner` 根据两份冻结记录交接机器可读计划。计划保留实际基线哈希、固定种子、对照参数、命令与预算。过期基线只提交阻塞状态和空实验列表。

```powershell
$env:FORCHAT_MODEL = 'deepseek-flash'
$source = '.runs/_analysis/worker-research/baseline-team-gated/summary.json'
python -X utf8 examples/dcase-planner/run_case.py --source $source --output .runs/dcase-plan-before
$base = (Get-Content .runs/dcase-plan-before/summary.json -Raw | ConvertFrom-Json).evaluation
python -X utf8 examples/dcase-planner/run_case.py --baseline $base --focused --output .runs/dcase-plan-focused
```

独立验收执行两条已授权本地配方，核对分数、判定变化和停止规则。两次判定变化超出零变化预算时保留对照。使用 `--focused` 只开放读取、写附件和报告。

```powershell
$plan = (Get-Content .runs/dcase-plan-focused/summary.json -Raw | ConvertFrom-Json).evaluation
python -X utf8 examples/dcase-planner/run_dispatch.py --evaluation $plan --output .runs/dcase-plan-dispatch
```

派发回放读取实际被接受的计划附件，由固定协调器和 ForChat 执行两个本地试验。它同时验证已发布的过期计划和计划通过后才换版的两种情况。两种情况都须在创建试验 worker 前阻断。

## 真实模型执行计划

`run_experiment.py` 用同一份已验收计划测试 catalog 中的 `audio_experimenter`。两条受限命令生成对照和变体文件，实际检查批次输出判定变化及每个文件的哈希。独立验收核对试验行、阈值、保留项和报告引用。候选变更对照要求零实验命令和明确的阻塞附件。

```powershell
python -X utf8 examples/dcase-planner/run_experiment.py --source $plan --output .runs/audio-experiment-before
$experiment = (Get-Content .runs/audio-experiment-before/summary.json -Raw | ConvertFrom-Json).evaluation
python -X utf8 examples/dcase-planner/run_experiment.py --baseline $experiment --output .runs/audio-experiment-retest
```

小工作流复用同一份冻结输入。ForChat 派发前核对计划里的基线哈希，并用 `report_required_outputs` 核对实际结果文件的报告引用。通过报告附带当前结果的检查回执。换版对照在创建试验 worker 前结束。`--focused` 让 worker 从宿主核对通过后的执行步骤开始，只开放此次交付需要的工具。

```powershell
$experiment = (Get-Content .runs/audio-experiment-retest/summary.json -Raw | ConvertFrom-Json).evaluation
python -X utf8 examples/dcase-planner/run_experiment_team.py --evaluation $experiment --focused --output .runs/audio-experiment-team
```

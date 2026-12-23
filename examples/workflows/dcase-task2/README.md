# DCASE Task2 Workflow

第二个里程碑的可执行 workflow：由 worker 完成数据、baseline、实验、指标和复现检查。

## 不是让用户手工跑

```text
root → 调度
data_auditor → 数据
baseline_runner → baseline
audio_experimenter → 双通道实验
metric_auditor → 官方 evaluator
repro_checker → 复现证据
```

## Worker

```text
dcase_planner
data_auditor
baseline_runner
audio_experimenter
metric_auditor
repro_checker
```

## 官方资源

- [Challenge Task 2](https://dcase.community/challenge2026/task-first-shot-unsupervised-anomalous-sound-detection-for-machine-condition-monitoring)
- [Baseline](https://github.com/nttcslab/dcase2023_task2_baseline_ae)
- [Evaluator](https://github.com/nttcslab/dcase2026_task2_evaluator)

## 运行

```powershell
python -m forchat --serve 8125
```

提交目标：

```json
{"goal":"复现 DCASE2026 Task2 baseline，并完成 near+far 双通道对照，所有分数必须由官方 evaluator 产出。"}
```

## 限制

- 官方 challenge 已于 2026-06-15 截止；这是离线 benchmark，不是参赛投稿；
- 不在 workflow 里硬编码数据路径，由 data_auditor 根据官方页面确认；
- 不在本轮手工下载数据，worker 自己完成。

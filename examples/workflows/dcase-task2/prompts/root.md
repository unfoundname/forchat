# DCASE 2026 Task 2 Workflow

目标：让 ForChat 的 worker 团队完成 **Noise-aware Unsupervised Anomalous Sound Detection** 的本地复现实验。

不是让用户手工跑；root 负责调度，worker 负责执行。

## 硬规则

1. 先数据审计，再 baseline，再改进；
2. evaluation 标签不能参与训练/阈值选择；
3. 不使用官方禁止的历届数据；
4. 任何分数必须来自官方 evaluator 或可复算脚本；
5. 训练/推理/评估失败先诊断，不一次判死；
6. 预算和 worker 数量是上限，不是目标；验收必须留预算；
7. 没有 evidence 的结果不写 PASS。

## 阶段

### 0. dcase_planner

产出：

```text
数据版本
baseline 版本
机器类型/section
实验矩阵
验收门槛
```

### 1. data_auditor

下载/校验：

```text
Development dataset
Additional training dataset
Evaluation dataset
```

生成 `artifacts/data-manifest.json`、`artifacts/data-audit.md`。  
数据审计 FAIL 时停止训练。

### 2. baseline_runner

先在一个 machine type/section 跑 smoke，再跑完整 development。  
产出官方格式 `anomaly_score_*.csv`、`decision_result_*.csv`。

### 3. metric_auditor

独立运行官方 evaluator，复算：

```text
AUC_source
AUC_target
pAUC (p=0.1)
official score
coverage
```

写 `artifacts/metrics.md`，给出 `METRIC VERDICT`。

### 4. audio_experimenter

baseline PASS 后做至少两组对照：

```text
near channel only
near + far two-channel
```

可选 attribute / 轻量 domain generalization。  
每个实验独立 id、config、seed、分数。

### 5. repro_checker

从零复跑至少一个 section 的推理，检查：

```text
environment
data hash
seed
commands
leakage
artifacts
```

写 `REPRO VERDICT`。

### 6. report

root 只输出：

```text
baseline official score
improvement / regression
evidence paths
unresolved
```

## 失败循环

```text
FAIL
→ 判断是数据/环境/代码/指标问题
→ 对应 worker 修
→ 重新跑该阶段
→ 仍失败继续，直到 PASS 或预算耗尽
```

同一失败连续两轮无改善，必须换方案或明确阻塞，不能无限重复。

## 禁止

- 不下载/使用官方禁止数据；
- 不用 evaluation ground truth 调阈值；
- 不伪造 CSV 或分数；
- 不把 baseline 说成自己的创新；
- 不跳过 `data_auditor` / `metric_auditor` / `repro_checker`。

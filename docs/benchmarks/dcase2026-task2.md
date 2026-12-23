# DCASE 2026 Task 2 — 第二个里程碑

Official challenge:

https://dcase.community/challenge2026/task-first-shot-unsupervised-anomalous-sound-detection-for-machine-condition-monitoring

## 任务

**Noise-aware Unsupervised Anomalous Sound Detection for Machine Condition Monitoring**

不是图像工业异常检测，而是**机器运行声音的异常检测**。

输入：

```text
双通道音频（近机器麦克风 + 远场麦克风）
机器类型 / section / 可选 attribute
```

输出：

```text
每个测试片段一个 anomaly score
每个测试片段一个 normal/anomaly decision
```

## 核心要求

- 只用正常声音训练；
- 处理 source/target domain shift；
- evaluation 机器类型在 development 中不可见；
- attribute 可有可无；
- 双通道、不同距离录音；
- 不能使用历届 DCASE Task2 数据或测试集训练。

## 数据

官方提供：

```text
Development dataset       4.8 GB
Additional training       2.8 GB
Evaluation dataset        0.56 GB
```

Development 包含 7 类机器，例如 fan、gearbox、bearing、slide rail、valve、ToyCar、ToyTrain。  
每类通常：

```text
990 条 source-domain 正常训练
10 条 target-domain 正常训练
100 条正常测试
100 条异常测试
```

Evaluation 使用 development 中未见过的机器类型。

## 指标

官方 score 是以下指标的调和平均：

```text
AUC_source
AUC_target
pAUC (p = 0.1)
```

decision result 另外计算 precision / recall / F1，但不参与最终排名。

## 参考实现

Baseline:

https://github.com/nttcslab/dcase2023_task2_baseline_ae

两种模式：

- simple autoencoder: 重建误差；
- selective Mahalanobis: Mahalanobis 重建误差。

Evaluator:

https://github.com/nttcslab/dcase2026_task2_evaluator

## 我们第二阶段的目标

第一目标不是刷榜，而是先做一个**可复现的 baseline benchmark**：

```text
下载 development dataset
→ 复现 baseline 训练/推理
→ 生成 anomaly_score_*.csv
→ 本地 evaluator 计算 AUC / pAUC / official score
→ 记录 CPU/GPU、耗时、版本、随机种子
```

第二目标：

```text
加入双通道/远场信息
→ 对比单通道 baseline
→ 做一个真正的 noise-aware 改进
```

## 暂不做

- 不下载/使用禁用数据集；
- 不用 evaluation ground truth 调阈值；
- 不伪造分数；
- 不在没有数据校验的情况下声称“复现成功”。

## 验收

```text
数据文件数量/哈希
训练日志
每个 machine_type/section 的分数 CSV
evaluator 输出
baseline 对比
环境与随机种子
```

## 与第一个 benchmark 的区别

```text
Bilibili：全栈 Web + 视觉/交互 + API/数据库
DCASE Task2：音频数据 + 模型训练 + 异常分数 + 指标复现
```

这两个 benchmark 不能共用同一套验收标准。DCASE 的关键证据是**数据、模型、分数和 evaluator**，不是页面截图。

## Workflow

```text
examples/workflows/dcase-task2/
```

它不是让人手工跑，而是由以下 worker 完成：

```text
root
dcase_planner
data_auditor
baseline_runner
audio_experimenter
metric_auditor
repro_checker
```

启动后 root 负责下载/校验、baseline、实验、指标和复现，不把执行责任推回用户。

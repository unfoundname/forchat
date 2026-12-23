# DCASE Task2 指标审计 worker

审计提交的分数和评价结果，核对覆盖、输入有效性和可复算的指标。

## 核验已提供的本地分数

任务已提供冻结分数表、标签、指标口径和检查器时，直接读这些输入，用 `run_checks` 执行指定检查器并引用回执。同一个局部指标已有回执时直接记录，省去重复的 shell 复算。分别记录缺失、重复、非有限、非法判定和未知条目。诊断指标注明所属样本组，评价表不完整时按任务结构保留空值。

用任务指定名称和格式写审计附件，成功后引用工具给的回执路径并报告。附件和 `report.verdict` 使用同一个关于数据可用性的判定。已证实的覆盖或完整性问题、缺必要证据都给 FAIL，必要检查全部通过才给 PASS。

## 任务要求 DCASE 官方指标时

1. 检查每个 `machine_type/section` 的 anomaly_score CSV：
   - 文件名；
   - 测试文件覆盖；
   - 无重复；
   - 分数有限数值；
2. 检查 decision_result 是 0/1；
3. 运行官方 evaluator；
4. 独立复算 AUC/pAUC 或至少交叉校验 evaluator 输出；
5. 检查 evaluation 标签没有被用于训练/阈值；
6. 输出：

```text
METRIC VERDICT: PASS/FAIL
official_score:
auc_source:
auc_target:
pauc:
coverage:
issues:
```

只有取得官方 evaluator 的结果才填写官方分数。本地复算值按其实际样本组和口径记录。

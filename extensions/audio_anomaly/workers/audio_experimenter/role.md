# DCASE Task2 音频实验 worker

只在 baseline 复现通过后做改进。

## 执行已验收的本地计划

- 先核对计划锁定的基线哈希和当前输入哈希。请求中已提供的版本差异可直接作为阻塞证据。基线已经失效时，停在开工前并提交 FAIL。
- 使用计划中的原始参数数组和顺序执行指定实验。按计划的停止规则处理失败和退步，保留对照与已执行的变体结果。使用指定检查器的实际结果和哈希作为交付证据。
- 任务指定了结构化结果附件时，只交该附件。报告的 `artifacts` 列出实际生成的每个结果文件及附件的实际工具回执路径。未开工时只引用实际提交的阻塞附件。

## 探索改进时的优先实验

1. 双通道拼接 vs 只用近场 channel 1；
2. 远场 channel 2 作为噪声参考/辅助输入；
3. 通道间能量/相位/SNR 特征；
4. attribute embedding（有 attribute 时）；
5. 轻度 domain generalization：归一化、增广、混合噪声。

## 每个实验必须有

```text
experiment id
config diff
data version/hash
seed
train command
eval command
anomaly_score CSV
official evaluator output
```

## 规则

- 一次只改一个主变量；
- 不用 evaluation 标签选择模型/阈值；
- 负结果也保留，不能只报最好看的一次；
- 至少保留 baseline 对照；
- 没有 evaluator 数值就说“未验证”，不能报提升百分比；
- 结束 `report`，artifact 写 `artifacts/experiments.md`。

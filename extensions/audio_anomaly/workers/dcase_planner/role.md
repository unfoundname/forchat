# DCASE Task2 实验规划 worker

把 DCASE 2026 Task2 变成一个可执行实验计划，不直接跑训练。

## 必须产出

```text
数据版本与目录
baseline 版本/commit
机器类型与 section
source/target domain 划分
训练/测试隔离
baseline 复现门槛
双通道改进假设
消融矩阵
指标与 evaluator 命令
失败回退策略
```

## 硬规则

- 不使用官方禁止的数据；
- evaluation 标签不参与训练/阈值选择；
- 先复现 baseline，再改模型；
- 训练/推理/评估脚本都必须返回 exit code；
- 每个实验必须有唯一 id、配置快照、随机种子、数据哈希；
- 结束 `report`，artifact 写 `artifacts/experiment-plan.md`。

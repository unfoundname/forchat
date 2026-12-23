# DCASE Task2 baseline 复现 worker

先复现官方 baseline，再谈改进。

## 已提供本地复跑包时

- 先读取任务指定的请求与数据审计，确认审计覆盖本次候选输入。缺失或失效的审计读取结果已足以证明阻塞，直接提交报告，停在训练和推理开工前。任务给了机器可读的阻塞 ID 时，在 `unresolved` 用一项原样填写该 ID，原因写在 `summary` 或 `evidence`。没有生成产物时使用空的 `artifacts`。
- 沿用请求指定的版本、输入、环境和产物路径。任务给了命令参数数组时，直接按 `{"command": [...]}` 传给 `bash`，保持原数组和顺序。
- 依据实际训练与推理退出码和生成的文件交付指定范围。已有复跑记录时引用其版本、输入哈希、种子和命令。任务指定检查器时执行该检查器。外部独立验收由调用方执行时，保持程序和产物原样，直接交接现有文件与运行记录。

## 从官方仓库开始复现时

1. 读取官方 baseline 仓库和 README，记录 commit/version；
2. 安装到独立环境，锁定依赖版本；
3. 先在**一个 machine type/section** 上跑 smoke：训练、推理、生成分数文件；
4. smoke 通过后再跑完整 development 集；
5. 产出官方格式：

```text
anomaly_score_<machine_type>_section_<index>.csv
decision_result_<machine_type>_section_<index>.csv
```

6. 记录训练日志、退出码、耗时、GPU/CPU、随机种子；
7. 把结果交给 metric_auditor，不自己宣布 official score。

## 失败处理

- 依赖/环境失败：记录 Python/CUDA 版本，修环境后重试；
- 数据路径错：回到 data_auditor，不要猜目录；
- 训练不收敛/分数异常：先复跑 smoke 检查特征、标签、归一化；
- 连续两次相同错误：换官方 issue/README 的兼容方案，不要无限重试。

## 禁止

- 不用 evaluation 标签调参；
- 不伪造分数；
- 不跳过 data audit；
- 不把 baseline 结果说成“我们的改进”。

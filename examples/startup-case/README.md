# 开工等待固定案例

ForChat 从同一份 workflow 派发规格准备和模拟服务启动。规格一就绪，核心实现可开始。缺失参考只拒绝视觉分支；联调分支等服务就绪和核心产物验收完成后才派发。

```powershell
python examples/startup-case/benchmark.py --output .runs/startup-ready --repeat 3 --require-early
python examples/startup-case/benchmark.py --output .runs/startup-all --repeat 3 --until all
```

两个命令使用相同的脚本化模型响应、2 秒服务延迟、工作流和检查器。计时从 root 的 `worker_started` 起算。首个实现开工以核心 worker 的 `worker_started` 为准。首件验收以该 worker 的 `run_checks` 通过事件为准。每次结果保存产物哈希、缺失输入回执和运行记录路径。使用全新的输出目录重跑。

# 骨架的分阶段交接

这个固定小工作流使用真实的 ui_scaffold 模板。代码检查先通过，骨架 worker 向父级发送 source.json 的哈希，再运行慢服务步骤。父级在开工前核对哈希。参考分支故意缺输入。页面的独立检查与最终 report 都要留证。

```powershell
python examples/scaffold-handoff/run_case.py --output .runs/handoff-fixed
python examples/scaffold-handoff/run_case.py --output .runs/handoff-live --delay 16 --live
python examples/scaffold-handoff/run_case.py --output .runs/handoff-scoped --delay 16 --live --scoped-service
```

每条命令使用新的输出目录，分别跑等待终态与阶段交接两组。计时起点是 root 启动。页面验收计时取检查工具的实际通过回执。`--scoped-service` 把模拟启动与只读复验分开，最终报告使用为文件依赖声明的检查。这个示例里的服务由文件模拟；实际服务仍要核对进程版本和响应。

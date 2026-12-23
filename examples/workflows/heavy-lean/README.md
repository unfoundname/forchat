# Heavy Lean

独立的精简派工试验。主控通过 `spawn(wait=true)` 启动一个 `coder`，执行者在同一运行工作区实现、自测并报告，主控根据实际结果签收。

| Worker | 工具 |
| --- | --- |
| `root` | `rename`、`read`、`bash`、`edit`、`write`、`spawn`、`report` |
| `coder` | `rename`、`read`、`bash`、`edit`、`write`、`report` |

`bash`、`edit` 和 `write` 复用 ForChat 的现有命令执行和文件编辑实现。默认入口只向 Worker 提供表中工具。

单执行者入口和团队入口的 Worker 在首批操作中调用 `rename`，根据当前派单给自己取一个可在运行拓扑中辨认的短名称，例如「SQLite 备份迁移」。

`bash` 是统一的终端入口。Windows 本地开发的命令文本使用常驻 PowerShell。需要直接运行程序时，可传 `command` 参数数组，例如 `["git","status","--short"]`。同一个 Worker 的后续命令可沿用当前目录和环境。

在仓库根校验配置。

```powershell
python -m forchat --check examples/workflows/heavy-lean/workflow.json
```

## 团队交付

`team.json` 单独运行团队任务。主控先异步派前后端统筹。两位统筹各在等待前派出至少两个独立切片，完整开发有足够独立工作时各派四至五项。父级收齐已检查的完整提交后在自己的工作树合并。主控合入两端后执行要求的正式测试、打包和验包，再由独立终验在整合候选核对实际行为与产物。

运行输入提供一个隔离项目种子、前后端共享契约、每个切片的输出与局部检查、真实联调命令和适用的打包命令。用宿主 `RunManager.start_prepared` 设置 `worktrees=True`，让两级派工从实际父提交建立各自的 Git 工作树。工作树里的文件工具使用相对路径，Git 操作沿用 `bash`。

```powershell
python -m forchat --check examples/workflows/heavy-lean/team.json
```

## 代码图谱

需要查询符号或依赖时，单独运行 `code-graph.json`。这个只读入口复用现有 CodeGraph MCP 的 `symbols`、`imports` 和 `find_symbol`，可以读取相关源码并直接报告结果。[CodeGraph 配置](../../../docs/extensions.md#code_graph)

```powershell
python -m forchat --check examples/workflows/heavy-lean/code-graph.json
python -m forchat --workflow examples/workflows/heavy-lean/code-graph.json --project-dir "<项目目录>" "查询指定目录内的符号和依赖"
```

# 运行插件示例

这个目录放开发示例，常规启动不会加载它们。请先阅读代码，插件有运行本机 Python 代码的能力。

| 目录 | 在宿主中的作用 |
| --- | --- |
| `demo-echo` | 声明并注册回显工具 `demo-echo.echo` |
| `compact-local` | 注册可选的压缩 Provider。主动压缩复用内置服务，自动压缩使用本地摘要，不额外请求模型 |
| `readme-first` | 提供「先读项目说明」执行循环和可单独选择的「只读检查」工具管线。执行循环通过依赖注入复用标准 Agent |

在 ForChat 源码目录打开一个新的 PowerShell，用当前窗口临时指定扫描目录。

```powershell
$env:FORCHAT_PLUGINS = (Resolve-Path -LiteralPath examples/plugins).Path
python -m forchat --plugins
```

启动 ForChat 后，在设置的「运行服务」中选择「本地摘要」。选择只对新任务生效。关闭这个 PowerShell 后，其他窗口仍使用原来的扫描目录。已保存的服务选择会保留，移除插件前请先切回可用服务。

将 `readme-first` 复制到应用数据目录的 `plugins` 下，启动应用后打开「设置 → Worker 执行范围」。在指定模板中选择「先读项目说明」后，带有 `read` 权限的新任务会尝试读取 README.md 的前 80 行，再由标准循环请求模型。可选的「只读检查」管线只允许读取、搜索、改名、压缩和提交报告，适合阅读类任务。要让模型也只看到这些工具，可以在同一处收窄工具清单。

插件的目录名与 `plugin.json` 的 `id` 相同。使用 `register(ctx)` 注册工具和服务，清单通过 `requires` 声明依赖。接口和调试方法见[插件运行时](../../docs/plugin-runtime.md)。

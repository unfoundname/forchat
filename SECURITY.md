# Security

## 支持范围

当前主要支持 Windows 本地运行。Linux/macOS 可以使用引擎和工具，但没有等价的文件系统/网络沙箱。

## 必须先知道的边界

- `bash` 可以执行任意代码。参数级 `policy` 不是沙箱。
- Windows ACL 写限制是可选的，只限制写，不限制读和网络。
- Windows AppContainer 网络隔离只覆盖显式启用 `network=none` 的运行；不是完整桌面隔离。
- 插件进程是独立进程，但内部仍然运行任意 Python 代码。
- SecretBroker 不会把值放进 prompt/事件日志，但子进程本身可以打印环境变量。
- 插件 manifest 权限只强制当前已实现的 `process/network/filesystem`；其他权限会拒绝启动。

## 推荐配置

```text
FORCHAT_SANDBOX=acl
FORCHAT_DEFAULT_NETWORK=none
FORCHAT_WORKTREES=1
FORCHAT_MAX_TOTAL_WORKERS=100
FORCHAT_MIN_FREE_DISK_MB=512
```

生产环境仍建议把高风险任务放进容器/VM，并配合独立数据库克隆、临时目录、备份和回滚。

## 报告漏洞

请通过仓库的 GitHub Security Advisory 私密报告，不要在公开 issue 中放：

- API key / token / 私钥；
- 可复现的提权步骤；
- 生产数据库连接串；
- 用户数据。

报告时请给出：

```text
版本 / commit
Windows 版本
复现步骤
影响范围
是否已有缓解
```

## 发布前检查

- 不把 `.env`、`.forchat/settings.json`、项目运行产物提交；
- 确认安装包内 sidecar 是当前版本；
- 确认 `network=none` 的运行实际被阻断；
- 未签名构建必须明确标注。

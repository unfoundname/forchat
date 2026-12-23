# 运行隔离

## Windows 项目任务

从已绑定项目的「当前工作目录」发起的新开发任务默认使用本地终端。宿主核对项目归属后选择执行方式，记录在 `isolation_policy.execution`。工作流和工具参数不能自行开启本地权限。旧的隔离任务续跑时仍保留隔离。

**只在信任项目及其依赖时使用本地开发。** Windows 本地项目的 Worker 命令使用当前账户和受限写入令牌。启动器保留普通完整性级别，只为选定项目配置当前用户与项目专用 SID 的修改权限。该权限项可以留在项目目录上。文件工具仍检查项目路径、敏感文件和派工范围，宿主仍过滤密钥变量。工作树用于分开改动。这个写入边界不提供账户级读取隔离，也不覆盖所有用户均可写的公共目录、硬链接或第三方自带的外部进程。

本地 Worker 启动的 Windows 命令将临时文件和包缓存留在项目的 `.forchat-sandbox-tmp/`。子进程的 `LOCALAPPDATA` 指向其中的 `package-cache`，这样依赖安装与打包阶段读取的是同一份 Electron 缓存。宿主与用户终端的环境变量不变。

- **本地开发**。一个 Worker 的一次执行共用常驻 PowerShell。首次进入分配的工作目录，省略 `cwd` 沿用上次目录，显式 `cwd` 相对于分配的根目录。正常的命令文本和参数数组共用目录及环境。启动预览时可用 `Start-Process` 将日志重定向至文件，随后在另一条命令里访问页面。命令超时先中断前台管道，Shell 自身无响应时才回收整棵进程树。停止或结束 Worker 会回收后台服务。新一轮执行另开会话。
- **隔离执行**。快照任务、安装交付以及显式隔离的项目保留 AppContainer。对不可信项目，可在启动 ForChat 前设置 `FORCHAT_SANDBOX=appcontainer`。要求断网时使用 `FORCHAT_DEFAULT_NETWORK=none`。远程队列不携带本地终端授权。

主控和项目 Worker 从目标目录的 `forchat-input` 取得确认稿及原始附件，通过运行工具读取计划、状态和报告。已有项目的 Git 历史沿用原仓库。空目录启动 Heavy 时建立项目自身的空基线。新建的 Windows 运行仓库使用支持 reftable 的 Git。

安装验收在当前运行绑定的可写 Windows 项目沙箱内创建试装目录、复制冻结安装包和启动安装器。未满足执行条件时，宿主只记录 `blocked` 回执，各步骤显示未执行。项目 AppContainer 约束本机进程，隔离 Windows 交付还需要独立的授权执行目标和安装、首启回执。

完成 Workbench 打包和验包后，宿主保存实际安装器摘要及从同一安装器读回的载荷清单。使用 `--installed-delivery <项目编号> <验收目标> --workbench-run <运行编号>` 可复制已签收的安装器字节，并在独立复验分支交给现有验收 Worker。原生安装回执在最终发布前再次核对提交、安装器字节、正式断言及截图。

登记了独立执行器的 Heavy 项目，可在同一运行内把当前验包产物交给 `installed_verify`。完整 Heavy 由主控派发，仅工程分支由分支入口派发。宿主只给直接派出的独立验收实例绑定安装工具，最终签收还要求该实例本轮的通过报告和独立来宾回执。部署配置更新或字节变化后，旧的签收自动失效。

任务管理员在现有受信任安装适配器的本机配置中登记 `isolated_windows_executor`，并由该适配器提供 `exercise_isolated_windows(request, capture)`。适配器负责认证控制端、为请求创建新 Windows 来宾、传入经过核对的文件、取得实测结果并确认销毁来宾。将 `request.manifest.installer` 替换为来宾输入目录里实际安装器的文件名，再通过 `python -m forchat.installed_guest REQUEST_JSON OUTPUT_DIR` 执行同一套安装和应用检查。适配器把截图字节通过 `capture` 交回宿主，将返回的断言截图引用替换为宿主回执中的路径。

适配器返回 `measurement` 和 `proof`。后者包含原始 `request.identity`、唯一的 `guest_id`、`platform="win32"` 和控制端确认的 `destroyed=true`。其余字段来自来宾实测，不从项目文件接受身份或销毁证明。已使用的来宾不能用于同一安装验收里的另一项检查。

项目可添加 `isolated_windows_ssh` 连接已部署的控制端，配置主机、端口、账号、本机 `identityFile`、固定主机密钥的 `knownHostsFile` 和远端 `controllerPath`。密钥文件要放在项目之外。远端启动器是管理员提前部署的固定 EXE 或 CMD，直接以原生进程转发二进制标准输入和输出。启动器调用 `python -m forchat.installed_controller --runtime <只读来宾运行时目录> --wsb <本机 wsb.exe>`。同一个项目只使用一个安装执行器。

宿主先通过 SSH 检查来宾控制端就绪以及有无已有会话，通过后才传实际安装器。控制端为每项验收创建并销毁自己的来宾，随后回传逐项测量和有哈希的 PNG。来宾网络、剪贴板和设备转发关闭，源文件和运行时只读。结果映射仅用于该次验收。安装器与测量器共享来宾用户，适用于受控候选的产品验收。

新版 `wsb.exe` 尚未可用时，控制端也可由微软签名的系统自带客户端启动单独的 `.wsb`。宿主只关闭这次启动的客户端，并在确认对应进程退出后才接收测量。已经运行的其他沙盒会阻止本次启动。

Windows OpenSSH 若在 Session 0 运行，启动器使用 `--desktop-task` 和 `--desktop-queue` 将请求转给已登录的桌面。任务定义由控制端的 `--print-desktop-task` 生成，再由操作者登记。任务使用同一用户的交互令牌和最低权限，按需启动无控制台的 `pythonw.exe`，无需登录触发器或常驻服务。两个进程通过本机固定磁盘上的私有目录交接，目录访问权限由操作者在部署时配置。

控制端启动任务前核对登记用户、执行参数和触发规则。桌面端先确认自己处于交互会话，再用本次请求创建来宾。超时或连接中断时保留已领取的作业与正在运行的来宾供核对，过期待领取的请求不会触发安装。

Windows 的两种项目执行模式共用 Node 子进程标准流适配。无法枚举上级文件夹时 PowerShell 从项目盘进入，用 `(Get-Location).ProviderPath` 取得物理路径。本地 Worker 不使用命令白名单。隔离模式保留其授权清单。普通命令默认超时 120 秒，本地长构建可显式申请超过 600 秒，仍受 Worker 的总时限约束。

命令观察以 Worker、交付轮、tool_call_id 写入 command_observations。output_contains 只筛宿主回显。Node 随 Shell 运行而非零退出时，可从子进程的退出记录取得首个诊断与有限的过滤前输出。observe_outputs 对声明的项目文件记录前后状态、字节数和 SHA-256；相同字节不能证明是谁重写过文件。宿主 stdout/stderr 原文留在运行附件（每流最多约 64 Ki 字符）；子进程样本最多每流 4096 字符。异常退出无法执行诊断回调或文件不可读时保留证据边界。

## 已接入

### IsolationPolicy

```text
filesystem: none | read_only | workspace | temp
network: none | loopback | egress
process: none | child | all
env: clean | inherit
read_roots / write_roots
timeout_seconds / memory_mb
```

### 执行入口

`Runtime` 在每个 worker 线程入口设置 isolation scope：

```text
ContextVar
→ subproc.run
→ exec.spawn
```

`subproc.run` 当前执行：

- `process=none`：拒绝子进程；
- `filesystem=none`：拒绝文件系统访问；
- `network=none`：Windows 使用 AppContainer 切断网络；非 Windows 平台 fail closed；
- `env=clean`：子进程使用脱敏环境；
- `timeout/memory`：收紧超时和内存上限；
- `filesystem=read_only/workspace`：在 Windows ACL 沙箱可用时设置写限制。

### Windows AppContainer 网络隔离

```text
forchat/sandbox_appcontainer.py
```

- 创建独立 AppContainer profile；
- 默认不授予 `internetClient` capability；
- AppContainer 内 Python 可运行，但网络连接被阻断；
- 只有显式设置 `FORCHAT_SANDBOX_NETWORK=allow` 才授予网络 capability；
- 插件 manifest 的 `network` 权限会映射到这个开关。

Profile 按 workspace 稳定复用，workspace 和 Python runtime 通过 ACL 获得最小读写权限。

清理（确认没有运行中的 run/插件）：

```text
python -m forchat.sandbox_appcontainer --cleanup --workspace <path>
```

会撤销该 workspace 的 AppContainer ACE，并删除共享 profile。

打包 sidecar 通过自身入口转发：

```text
forchat-sidecar.exe --sandbox-appcontainer --workspace ... -- <cmd>
```

`exec._wrap_sandbox` 在 frozen 模式下使用这个入口，而不是 `python -m`。

已在 Windows 上重新构建 sidecar 并验证：

```text
forchat-sidecar.exe --sandbox-appcontainer ... echo 成功
forchat-sidecar.exe --sandbox-appcontainer ... curl 退出码 6
```

### 审计

如果 Runtime 收到 isolation policy，会在 run 事件流写入：

```text
isolation_policy
```

包含 filesystem/network/process/env/roots/timeout/memory，便于复盘本次运行实际声明的隔离边界。

### RunWorkspace

```python
workspace = RunWorkspace.temporary()
workspace.worker_dir("worker-a")
workspace.cleanup()
```

提供：

- 每个 run 一个根目录；
- 每个 worker 一个子目录；
- worker_id 路径安全校验；
- cleanup。

它只是路径生命周期；git worktree、文件复制、merge 由工具/workflow 决定。

### Git worktree

`forchat/worktree.py` 提供：

```python
GitWorktree.create(repo, path, ref)
GitWorktree.remove()
```

通过 `subproc.run` 执行 `git worktree add/remove`，可用于给 worker 创建独立工作树。

启用方式：

```text
FORCHAT_WORKTREES=1
```

或构造 RunManager 时传 `use_worktrees=True`。

启用后每个 worker 会得到独立 worktree；工具的相对路径基于当前 worker workspace，而不是进程 cwd。运行结束会自动 remove。

### 插件宿主写隔离

插件子进程现在通过 `exec.spawn(sandbox=True)` 启动，并在 Windows ACL 可用时：

```text
插件目录 workspace-write
插件目录外写拒绝
```

插件启动前还会检查 manifest permissions：

```text
requested ⊆ granted
```

当前真正强制的权限只有 `process / network / filesystem`；`screen / input / audio / camera / clipboard / browser / secrets` 没有宿主能力桥时会拒绝启动。

默认授予 `process`；额外权限通过 `FORCHAT_PLUGIN_GRANTS` 或 `PluginRuntime(grants=...)` 提供。未授权插件不启动。

注意：这只限制写和启动门禁，不限制读和网络。

### SecretBroker

`forchat.primitives.secrets.SecretBroker` 提供：

- `put`；
- 短期 `lease`；
- 按 scope 解析；
- 过期/撤销；
- 值不进入 `repr`。

工具应拿 handle，不应拿明文密钥。

执行边界：

```text
Runtime(secrets=...)
→ secret_scope
→ subproc.run 子进程环境
→ 不进 prompt、不进事件日志
```

事件日志只记录 `secrets_bound` 的名称。

### 内存硬配额

本地开发默认不设单进程内存硬上限，也不自动限制 pnpm 并发。可通过 `FORCHAT_MEMORY_MB` 显式设置上限。其他模式的默认单进程上限为 512 MiB。

- Windows：Job Object `JOB_OBJECT_LIMIT_PROCESS_MEMORY`；
- POSIX：`RLIMIT_AS`；
- 配额安装失败时 **fail-closed**，不会让进程以无限制方式继续运行；
- 错误通过 `SandboxUnavailable` / `MemoryQuotaError` 返回；
- API 的 `POST /runs` 支持 `"memory_mb": 256`，该上限应用于该 run 的工具子进程。

注意：`memory_mb` 是**单子进程**硬上限；整个 run 的聚合上限用 `run_memory_mb`。

### Run 级聚合内存

Windows 上可设置：

```text
FORCHAT_RUN_MEMORY_MB=2048
```

或 API：

```json
{"run_memory_mb": 2048}
```

实现：

```text
RunManager 创建 Job Object（JOB_OBJECT_LIMIT_JOB_MEMORY）
→ 同一 run 的所有工具子进程 AssignProcessToJobObject
→ 超出聚合上限由 Job Object 处理
→ run 结束 CloseHandle
```

POSIX 目前没有 cgroup 后端：

```text
run_memory_mb > 0
→ 明确拒绝启动
→ 不伪装成已支持
```

### Run 级 CPU 时间

Windows Job Object 还可设置聚合用户 CPU 时间：

```text
FORCHAT_RUN_CPU_SECONDS=300
```

或 API：

```json
{"run_cpu_seconds": 300}
```

这是整次 run 的累计 CPU 时间上限，不是 CPU 百分比限流；超限由 Job Object 终止。

### Run 级磁盘预算

可设置工作区软硬边界：

```text
FORCHAT_RUN_DISK_MB=4096
```

或 API：

```json
{"run_disk_mb": 4096}
```

实现方式：每次工具调用结束后统计 workspace 大小；超过预算时记录 `run_disk_exceeded`、请求停止 run，并拒绝后续工具结果。

注意：这是**工具边界检查**，不是文件系统级瞬时硬隔离；单个进程在两次检查之间仍可能短暂写入超量。

### 运行资源审计

每次 run 会写入：

```text
run_resource_limits
  memory_mb
  run_memory_mb
  run_cpu_seconds
  run_disk_mb
```

run 摘要和桌面「运行数据」面板可以查看这些上限；磁盘超限会额外记录 `run_disk_exceeded`。

`run_disk_used` 采样会汇总磁盘峰值和采样次数，在「运行数据」面板显示。

### DatabaseClone

`DatabaseClone` 记录：

```text
source_ref, target_ref, schema,
row_limit, status, expires_at
```

执行器：

```text
forchat/dbclone.py
SQLiteCloner
PostgresCloner（需要 pg_dump/psql）
```

SQLite clone 已有测试；PostgreSQL 适配器只在本机工具存在时可用。


## 仍未完成

- Linux/macOS 没有文件系统沙箱；
- Windows ACL 只限制写，不限制读、硬链接；
- AppContainer 只覆盖 network=none/allow 的进程；不是完整桌面隔离；
- 插件 manifest permissions 是启动门禁 + AppContainer 网络能力，不是完整系统调用隔离；
- SecretBroker 已接入 Runtime→subproc 环境边界，但没有外部 vault 后端；
- DatabaseClone 的 PostgreSQL 适配器未实测；
- 资源预算：子进程内存、run 聚合内存（Windows）、超时和全局 worker 槽位；CPU、磁盘、cgroup 还未做。

## 验证

```text
tests/test_primitives_contracts.py  8/8
tests/test_subproc.py               5/5
tests/test_worktree.py              2/2
tests/test_dbclone.py               3/3
tests/test_plugin_runtime.py        2/2
tests/test_sandbox_appcontainer.py  2/2
tests/test_sandbox_command.py       1/1
tests/run_all.py                    通过
tests/test_layering.py              通过
```

## 原则

> 不能把“声明了 isolation policy”当成“已经隔离”。  
> 不支持的隔离维度必须 fail closed，不能静默放行。

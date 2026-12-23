# 安装交付

协调者按用户目标派实现、冻结安装件和派独验。独验自行编写用例并在安装后的真实窗口执行。项目会话保存运行记录，产物页可打开 `installed-delivery.html`，其中每一步保留预期、实际观察和实拍。失败步骤之后尚未执行的断言会标明状态。

在本机显式注册受信任的项目适配器：

    python -m forchat --installed-delivery path/to/project-adapter.json --register

注册后，从项目会话选择 `installed-delivery`，或在 CLI 运行：

    python -m forchat --installed-delivery PROJECT_ID "用户目标"

配置文件指定 `project_id`、`workspace`、`write_roots`、`adapter`、安装目录内的 `exe`、独立 profile 内的 SQLite `database`，以及可选的应用环境 `app_env`。适配器由本机操作者提供，放在候选工作区之外。桌面项目任务使用 `freeze_for(workspace, run_id)` 和 `typecheck_for(workspace)`，独立 CLI 也支持绑定原目录的 `freeze()` 和 `typecheck()`。构建回执指定 candidate、installer、installer_sha256 和 payload（安装相对路径 → SHA-256）。本机驱动支持每用户 NSIS 安装和 Electron 窗口，沿用当前进程隔离与系统执行策略。

适配器可以用 `adapter_helpers` 声明辅助文件，例如 `["helpers/package.py", "helpers/toolchain.json"]`。路径相对适配器本身所在目录，填写它会读取或执行的每个辅助文件，包括间接依赖。宿主登记这些文件的 SHA-256，在导入适配器和调用构建或类型检查前复核。已登记的文件变更后需由操作者重新注册。

同一用例跨候选复测时保留 case 名。更改原计划需要记录 revision_reason。每个正式用例都须通过当前安装包的哈希核对；探查结果不能代替签收。协调者可以读取失败回执并向原实例续派；尚有可处理的断言失败时，运行可从原上下文继续。同一未变的失败只触发一次自动恢复，系统策略拦截的同一文件不反复启动。

宿主在操作安装窗口前，从该 Electron 的浏览器级 CDP 取得唯一的浏览器 PID，用 Windows 核对它实际运行的可执行文件，并关联到冻结的渲染入口。首启回执记录实际 PID、安装路径和渲染地址。取不到身份、有多个候选进程或可执行文件不符时，该次验收失败。旧回执中的启动器 PID 无法用于首启签收。

要验证首次设置是否在空白配置中真正落盘，给 `verify_installed` 的计划加 `fresh_profile: true`，省略 `seed`。指定产生写入的点击步骤，宿主在该操作前记录数据库状态，首次退出后读回隔离 profile 中的 SQLite。证据包含完整性结果、快照 SHA-256 和实际 JSON 值。点击前已是预期值、没有执行点击、数据库没有写入或读回值不符时都不会通过。操作和屏幕断言照常记录，SQLite 核验另占一条回执。

```json
{
  "after_step": 2,
  "table": "settings",
  "where": { "key": "app" },
  "column": "value",
  "json_path": ["theme"],
  "equals": "dark"
}
```

上面的对象填在计划的 `database_check` 字段。`after_step` 是从 1 开始的点击步骤号，`where` 须定位唯一数据行。`json_path` 按对象字段逐层查找，预期值比较类型和值。宿主只读取可直接核对的 SQLite 快照。有未合入的 WAL 时需要应用先正常落盘。

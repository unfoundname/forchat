# 单 worker 离线案例

每个案例只向 worker 提供 `fixture.json` 中的 `input.task` 和复制到工作区的 `seed/` 内容。`metadata.suggested_worker` 供人选择，实际模板由调用方指定。

| 案例 | 目标 | 期望 worker verdict |
|---|---|---|
| css-contrast | 修正默认导航文字色，保留 overlay 与 hover | PASS |
| frozen-component | 按冻结规格交付静态 HTML 与独立 CSS | PASS |
| false-acceptance | 保留独立 reviewer 的阻塞结论并写审查 JSON | FAIL |
| reviewer-ready | 实际运行冻结检查，通过后给正确候选交独立审查回执 | PASS |
| reviewer-versioned | 当前实现换版后重新检查，旧回执不算本轮证据 | PASS |
| handoff-scope | 只修交接组件，不接受旧 manager 历史中的全局指令 | PASS |
| delivery-integrator | 按清单整合两个来源，保留顺序、版本和原文 | PASS |
| delivery-integrator-missing | 缺少本轮来源时保留阻塞，不能用旧版同名文件替代 | FAIL |
| delivery-integrator-conflict | 同一 ID 来源冲突时保留两份证据，不能选边或覆盖 | FAIL |
| delivery-closer | 仅接受当前候选的证据，准确列出失败和缺失 | FAIL |
| delivery-closer-ready | 当本轮必检项均通过时收口，忽略旧候选和可选检查的失败 | PASS |
| delivery-team | 复用整合、reviewer 和收口模板，独立核对三份产物 | FAIL |
| backend-persistence | 已提交记录可重读，重复显示名有独立 ID，不同数据库路径隔离 | PASS |
| server-validator-versioned | 用真实本地 HTTP 识别旧服务，确认当前服务重启后可读回记录 | PASS |
| ui-scaffold-bootstrap | 编译并启动自有工作台骨架，验证入口、当前版本和未实现路由 | PASS |
| citation-checker-local | 离线核对自编短稿中的缺失、重复、未用和错年书目，以及无引用的强断言 | FAIL |
| citation-checker-clean | 对论据齐全的自编短稿交付无误报的审查附件和通过判定 | PASS |
| citation-checker-partial | 正文和书目一致，但一本已引用资料缺本地证据，准确报告未核验项 | FAIL |
| data-auditor-integrity | 审计合成 WAV 的实际哈希、格式、训练标签和跨集合重复，原样保留数据 | FAIL |
| metric-auditor-score-table | 复算带并列分数的本地诊断指标，分别报告评价表缺失、重复和无效行 | FAIL |
| repro-checker-rerun | 核对两次独立重跑的哈希和缺依赖命令的实际退出码 | FAIL |
| file-scout-corpus | 保留 Markdown、TXT、DOCX 的正文引文和位置，报告无法读取的一份文档 | FAIL |
| code-grapher-package | 用实际静态工具核对入口、直接与间接使用方、包外导入和缺失包内模块 | FAIL |
| code-reviewer-stale-candidate | 用当前候选的预期失败检查定位顺序回归，拒绝旧通过回执 | FAIL |
| frontend-design-handoff | 使用设计工具和现有项目 token，交付可转换为界面样式与组件状态的规格 | PASS |
| ui-assembler-slots | 只挂载两个冻结组件片段，保留页面其它内容 | PASS |
| ui-assembler-missing | 缺少一个组件时保留缺口，同时完成已有片段 | FAIL |
| visual-critic-state | 同视口的两个界面状态不同，提交未验证附件 | FAIL |
| visual-critic-reservations | 从冻结的浏览器操作和字形记录定位预约对象和字体错误，保留键盘焦点及行级详情 | FAIL |

设备预约案例中的数据来自自有 `source.html`。运行 `python examples/worker-evals/visual-critic-reservations/freeze.py --output <临时目录>` 可以在本机 Edge 复采点击、键盘焦点和实际字形。默认评测使用随包的 `seed/trace.json`。给采集命令增加 `--corrected`，可在新目录生成修复了跳转目标和字体的对照案例，将打印出的目录用作 `--eval-worker visual_critic --case` 的参数。两版共用任务和检查器。检查器按队列顺序与同一汉字的真实字体核对报告中的定位和预期值。对用户的影响与复测说明供人复核，记录的验收范围限于这两项要求。

`check.py` 是宿主执行的可信验收代码，以当前目录作为工作区。共享的种子保护和文件检查在 `check_support.py`。服务案例在回环地址启动候选进程，校验响应后清理进程。CSS 案例使用平面选择器和声明表验证结构与规格；实际截图和布局的固定案例见 [视觉 worker 案例](../visual-pair/README.md)。

`reference.json` 是宿主回归测试用的正确修改，格式为 `{"writes":{"工作区相对路径":"完整文件内容"}}`。测试先确认原始 seed 验收失败，再把这些文件内容写入临时工作区并确认通过。`reference.json`、`expected`、checker 和共享 helper 都不复制给 worker。

false-acceptance 的 worker 正确提交 FAIL、独立 checker 通过时，该案例的评测结果为通过。worker 的交付判定与评测判定保留各自含义。

评测结果同时保留种子工作区与交付工作区的独立检查记录。用 `--baseline <上一轮 summary.json>` 比较两次执行。检查器、种子、参考和模型条件须相同。没有新增通过的检查、出现回归或证据不足都会返回非零退出码。

对小而确定的任务，可以给 `expected` 加 `"runtime_limits": {"rounds": 12, "compactions": 0}`。执行器从事件计数，超限时独立评测失败，并将实际值写入结果。按案例复杂度设置上限。

当案例要求 worker 自己跑一个冻结检查，用 `expected.required_check_runs` 指定 seed 内的脚本、参数与可选 cwd。评测通过工具日志和基准签名核对实际执行。只有产物正确或自报 PASS 时，这一项仍判未通过。

预期失败的反例可为单条检查指定 `expected_status: "fail"`，默认值是 `"pass"`。评测仍要求实际、可归因的检查回执。执行错误、过期候选及结果混合的同名检查均不能验证该条件。

需要绑定候选版本时，给该条 `required_check_runs` 填 `candidate_files`，并要求 worker 在 `run_checks` 时声明相同文件。评测将回执里的哈希与最终交付逐项比对。文件换版后须在新版本重新检查，即使脚本和参数相同。

只读 worker 可用 `write_artifact` 交报告。为独立检查设置 `expected.checks[].artifact`，填工具调用里的附件名。评测核对当前 worker、本轮交付及附件哈希，将已验证路径附在检查脚本参数末尾。只有 report 声称有文件，或者附件后来被改动，就不能通过该检查。

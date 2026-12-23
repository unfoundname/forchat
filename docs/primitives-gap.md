# 原语能力与剩余缺口

原语提供通用执行、记录和装配机制。具体业务能力和判分标准放在工具、worker、workflow 与评测案例中。
新增机制前先扩展已有实现，并证明删去该机制后某项能力确实无法表达。

## 已接入的机制

| 能力 | 实现与使用方式 |
|---|---|
| Worker 模板 | WorkerTemplate 是唯一执行模板，catalog 与 workflow 的 use、评测入口共同使用 |
| 执行与派生 | 同一个 Runtime 执行循环；spawn、wait_workers、report、预算、scope、hooks |
| 上下文交接 | fork_context 将父对话作为历史传入子模板，子模板身份和本次任务保持有效 |
| 同实例续派 | 同一活跃 run 内，父级/root/host 经 send_worker 续派 done/failed 子实例 |
| 状态与恢复 | 增量消息快照、事实、私有计划、事件投影、恢复；历史报告与当前交付分开 |
| 检查与报告 | 严格 report 参数、实例检查门禁、共享目录可见修改后的检查失效 |
| 隔离与资源 | RunWorkspace、注入的 IsolationPolicy/SecretBroker/Job、受限子进程与唯一进程出口 |

续派保留实例 ID、工作目录、会话、scope 和累计预算；新轮重新验证，旧报告保留。
已停止实例不隐式复活。整个 run 已关闭后的恢复仍走原恢复入口。

## Worker 独立评测已经接线

代码：

- `forchat/evaluation.py`：案例装配与结果汇总；
- `forchat/evaluation_cases.py`：案例验证、冻结与完整性核验；
- `forchat/evaluation_fingerprints.py`：可取得的版本来源；
- `forchat/checks.py`：与 run_checks 共用的确定性检查执行器；
- `forchat/primitives/worker_contract.py`：EvalFixture、EvalResult、Evaluation。

每次重复创建独立工作区，通过同一个 Runtime 运行实际叶子模板。worker 只获得任务和 seed，
独立检查器决定是否符合案例要求。自报 verdict、执行状态、评测 verdict 分别记录。
管理模板通过团队案例验证，不通过关闭派生或完成门禁来假装完成单 worker 评测。

未接入的 WorkerSpec 已删除，避免与 WorkerTemplate 成为两套定义。
没有增加评测专用执行循环、registry、scheduler 或 EvalRun 数据声明。

使用与案例格式见 [Worker 设计](worker-design.md)，命令见 [README](../README.md#单-worker-评测)。

## 不能把数据声明当作执行能力

environment.py、execution.py、authoring.py 中仍有资源、外部任务、发布、证据和变更的数据契约。
其中每个类型是否已参与实际执行，应以调用点和端到端证据判断。
定义 ReleaseManifest、EvidenceBundle 或 DeploymentPlan 不代表自动发布和回滚已经完成。

优先接通实际使用的机制；没有生产调用的声明应在对应功能实施时收敛或删除，
不继续为假想需求增加字段和类型。

## 后续需要验证的缺口

1. **Worker 的能力稳定性。** 当前叶子评测入口可用，仍需真实模型重复运行、更多未见案例，
   以及同实例返修和小团队集成评测；一次案例通过不代表整个工作流稳定。
2. **验收来源。** 同 Runtime 能观察到的工具修改会使检查过期；外部进程未知写入、
   服务实际加载版本和部署结果，应由固定的独立终检验证。
3. **版本可复现性。** 已记录解析模板、技能、工具 schema、可得源码及模型配置。
   远端工具、动态闭包、模型服务的不可取得版本明确为 unknown，不能声称完全锁定。
4. **交付闭环。** 构建、独立验收、部署 smoke 和回滚需要 workflow/tool 层真实接通，
   并绑定同一交付版本。具体实现留在该层，不因缺少接线就添加领域原语。

## 领域能力的位置

页面理解、图像匹配、交互检查、内容处理与部署适配位于 tools/worker/workflow。
案例中的参考、期望答案与判分脚本属于评测包。
具体复刻目标及其页面、接口、项目代码属于一次运行的输入和产物，不写进核心机制。

现有执行工具统一为 bash，shell 通过显式参数进入。
原语保持少量、稳定、通用，能力通过实际调用和可复现案例证明。

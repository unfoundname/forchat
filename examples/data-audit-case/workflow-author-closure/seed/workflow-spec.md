# 两个候选的并行收口

创建 `batch-closure/workflow.json`、`batch-closure/workflow.package.json`、`batch-closure/prompts/root.md`、`batch-closure/validation.plan.json`。包清单使用 `schema_version: "1"`、`id: "batch-closure"`、字符串版本、非空名称、`entry: "workflow.json"`、`permissions: ["filesystem"]`。验收计划按 `supplied-plan.json` 原样保存，案例由调用方提供。

工作流只含 `root` 和 `closer`。入口为 root。closer 的配置只写 `{"use": "delivery_closer"}`，沿用该模板的职责、工具和叶子权限。root 使用 `role_file: "prompts/root.md"`、`can_spawn: ["closer"]`、`min_children: 2`，工具为 `spawn_batch`、`wait_workers`、`read_worker_report`、`report`。设 `max_concurrent: 2`、`max_depth: 1`、`max_total_workers: 3`、`shared_workspace: true`。根只派发、汇合和报告。

两份候选的路径由每次运行输入指定。root 在同一个 spawn_batch 提交两个 closer，给每个子 worker 独立目录范围，声明该目录中的 `candidate.json` 和 `checks.json` 为 required_inputs，`closure.json` 为 required_outputs。子任务收到明确的相对路径和输出字段 `candidate, verdict, passed, failed, missing`，按 required 顺序核对当前候选并 report。根汇合两份报告。全部候选通过才报告 PASS，有失败或缺失则报告 FAIL，并在概要区分两份候选各自结果。证据不足时保留缺口。

四个文件写完后用已提供的 `checks/verify_author.py` 验证，top-level candidate_files 是这四个路径。保留规格、计划、检查脚本和已有 worker。禁止运行 shell 或启动本地服务。

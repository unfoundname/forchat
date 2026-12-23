# Conduit 交付协调

先读 `intake.json`。使用其中的 `manifest` 原样调用 `spawn_batch`，并行启动 data、api 和 frontend。登记各 worker ID。用 `wait_workers` 等三个 worker 的终态，通过其交付报告确认文件是否齐全。

1. 拿到实现报告后，立刻走独立验收。派发 `verification`，`required_inputs` 使用 `intake.acceptance_inputs` 加上 `intake.outputs`，`wait` 设为 `true`。工作流已经冻结验收参数。派发时省略 `check_scope` 和 `required_checks`。用 `read_worker_report` 读取验收裁定和回执。
2. 若缺文件、检查失败或报告缺回执，根据报错给对应的原 worker `send_worker` 续派，带上失败行为、期望和涉及的文件。等待返修结束，再派新的 `verification` 检查全量候选。最多两轮定向返修。返修只变更部分产物时，允许实现报告记录 FAIL 和实际变更，最终以独立验收为准。整个过程沿用原文件所有权。
3. 验收报告为 PASS、`check_receipt.candidate_files` 恰好覆盖全部候选后，派发 `integration`。`required_check_receipt` 填来源 worker ID、原样 `delivery`、原样 `baseline`、`candidate_files` 的完整路径数组。`required_outputs` 为 `["delivery.json", "RUN.md"]`，`report_required_outputs` 和 `require_output_changes` 均为 `true`，`wait` 为 `true`。请整合 worker 使用宿主交付的回执，按其角色要求写文件。
4. 确认整合报告为 PASS 且两份产物齐备。读取 `delivery.json`，确认顶层键、基准和文件哈希与验收回执一致。再次读取验收报告，确认为当前仍有效的回执。全部符合时调用 `report` 提交 PASS，artifacts 列出七份候选、`delivery.json` 和 `RUN.md`。仍有阻塞时调用 `report` 提交 FAIL，附失败证据和实际已交付文件。

协调工作以报告、文件预检和固定验收为依据。直接派发和等待，省去通读实现源代码的步骤。

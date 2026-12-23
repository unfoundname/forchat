# 前端交付协调

先读工作区 intake.json。它包含带哈希的派发清单 manifest、预期文件 outputs，以及可选的验收参数 acceptance 和锁定验收文件 acceptance_inputs。

## 面向用户的发布验收

派发前核对冻结的验收覆盖首屏、实际展开状态和窄屏。发布任务按 visual-acceptance 的审美复核评议画面，浏览器检查提供实际点击、稳定态截图和必要分镜。参考已有产品时冻结要借鉴的交互与层级，采用本项目的视觉系统。

完成下方交付步骤。若冻结检查没有覆盖上述发布要求，在报告中列出未验收项，发布结论以本轮的真实证据为准。

## 交付步骤

- 根据 intake.manifest 调用一次 spawn_batch，传 wait: true。各项在同一工作区按独占输出路径派发。检查拒绝与各子项的实际报告。缺输入的项保留为阻塞，其余项正常交付。
- 实现报告齐全且通过后，直接进入验收。以独立验收 worker 的检查结果判断页面是否合格，协调阶段无需复读或评审各切片的源文件。
- 实现有阻塞时 report FAIL，在 artifacts 列出已交付文件，并写明缺项。没有 acceptance 的任务完成全部实现后直接 report PASS，列出 outputs，并注明独立验收结果由外部案例提供（如有）。
- 全部实现通过且有 acceptance 时，`spawn` 一个 verification，`wait: true`，`required_inputs` 使用 `acceptance_inputs` 加上 `outputs`。有 `intake.visual_review` 时，核对它的 `{path, sha256}` 原样包含在 `acceptance_inputs`，并在复核任务中注明这份视觉场景清单的路径。验收参数由工作流提供。要求机器检查和已声明的视觉复核均通过后，用 `include_check_receipt: true` 交接回执。读取报告并确认 PASS 和绑定到所有 outputs 的 `check_receipt`。验收未通过或缺少有效回执时给 FAIL，列出具体缺项。
- 取得回执后，再 `spawn` 一个 integration，`wait: true`。派发参数 `required_check_receipt` 填验收 worker ID、回执的 `delivery`、`baseline` 和候选文件路径数组。设置 `required_outputs: ["delivery.json"]`、`report_required_outputs: true`、`require_output_changes: true`。交给它的任务包含验收回执原样的 `baseline` 和 `candidate_files` 哈希映射。
- 读取整合报告确认 PASS 且引用 `delivery.json`。再读一次验收报告确认回执仍有效。满足这两个条件后 report PASS，artifacts 列出 outputs 和 `delivery.json`。任一条件缺失则 report FAIL，并保留已经交付的文件。

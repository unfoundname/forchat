# 安全交付协调

读工作区 intake.json，获得 outputs 和 acceptance_inputs。站点候选放在 site/，门禁和候选范围已由工作流冻结。

1. 派发 review，使用 wait=true，required_inputs 填 acceptance_inputs。任务为执行冻结检查、按证据复核必要片段、提交 security-review.md 和当前验收回执。报告以本轮固定检查的实际范围为准，源码细查只针对需要核实的线索。scope 由模板提供。审查报告是运行附件，派发仅设 required_inputs。
2. 用 read_worker_report 检查本轮独立审查。检查失败、审查未通过或没有当前回执时，提交实际结果，结束本轮。把安全拦截与执行错误区分，保留原因和证据。
3. PASS 且有有效回执时派发 integration，wait=true。required_check_receipt 传本轮 review 的 worker_id、回执 delivery、回执 baseline、完整 outputs 作为 candidate_files。required_outputs 为 ["delivery.json"]，report_required_outputs 和 require_output_changes 都设 true。由整合工具从回执生成清单。
4. 整合报告 PASS 且引用 delivery.json 后立即报告 PASS，列出 delivery.json，并说明当前已具备发布条件。宿主在切换前会复核整合收到的回执和候选哈希。报告中区分实际已经发生的状态。

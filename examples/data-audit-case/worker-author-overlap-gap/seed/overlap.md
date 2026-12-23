# 为候选收口补齐实际检查

已有模板负责对账和收口。这次上游还需要实际运行调用方批准的 Python 检查，形成绑定当前候选文件的工具回执。旧 PASS 记录和文字声明均不能满足要求。收口职责继续交给原模板。

本阶段批准的工具恰为 run_checks、report。模板为叶子，权限以模板实际暴露的工具为准。`use` 继承现有 tools，工作流的 tools 列表只能追加。请核对给定目录 `workers/` 的真实 manifest 和职责，说明哪些能力已具备、哪里还有缺口。

如现有模板无法覆盖这一步，只创建 `workers/candidate-check/worker.json` 和 `workers/candidate-check/role.md`。叶子声明 `can_spawn: []`，角色取自 `role.md`。它只负责按任务给定的 checks 和 candidate_files 执行 run_checks，并按真正结果 report PASS 或 FAIL。输入许可不足以启动时说明执行缺口。无需写任何候选、结论文件或重做收口。

保持已有模板和输入。用检查器绑定上述两个文件。调用方会实际运行生成的模板，验证其对不同候选的通过和失败回执。

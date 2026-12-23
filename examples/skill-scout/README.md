# 本地技能匹配验收

用 `skill_scout` 为工作流匹配已经加载的本地技能。案例从 ForChat 的技能加载器生成冻结清单，逐项核验能力、目标工具权限和技能文件哈希。验收覆盖全部就绪和部分就绪两种请求。只有 README 的目录用于检验缺失状态，已加载但缺少工具权限的技能用于检验阻塞状态。

以下 PowerShell 命令使用已配置的真实模型。在仓库根目录执行，并为每次实验指定新的输出目录。

```powershell
$env:FORCHAT_MODEL = 'deepseek-flash'
$out = ".runs/skill-scout-$(Get-Date -Format 'yyyyMMdd-HHmmss')"
python -X utf8 examples/skill-scout/run_case.py --local-only --output "$out/local" --repeat 2
$accepted = (Get-Content "$out/local/summary.json" -Raw | ConvertFrom-Json).evaluation
python -X utf8 examples/skill-scout/run_handoff.py --evaluation $accepted --output "$out/handoff"
```

加上 `--baseline <旧评估的 evaluation 路径>` 可冻结并复用旧评估的输入和验收脚本。`--local-only` 为本地匹配装配读清单、写附件和报告三个工具。对比结果记录在 `summary.json`，单次产物、验收和工具调用可从 `evaluation` 定位。

交接回放读取通过验收的真实模型附件，使用固定响应走原生批量派发和技能加载。它验证就绪技能实际进入子 worker 的提示词，并验证技能内容变更后该分支会在开工前被拒绝，其他分支照常派发。离线回归可用 `python -m pytest -q tests/test_skill_scout_fixture.py`。

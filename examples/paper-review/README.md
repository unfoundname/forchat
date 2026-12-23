# 论文审稿与同一稿件复审

三份固定稿件共用四场配对延迟记录。初稿声称每场都更快，放宽版声称每场都不更慢，修订版只陈述实际计数。评测从模型写入的真实附件核对结论、原文位置、反例行和修正项，并检查输入文件和最终报告引用。

在仓库根目录用已配置的真实模型运行。

```powershell
$env:FORCHAT_MODEL = 'deepseek-flash'
$out = ".runs/paper-review-$(Get-Date -Format 'yyyyMMdd-HHmmss')"
python -X utf8 examples/paper-review/run_case.py --output "$out/solo" --repeat 2
$accepted = (Get-Content "$out/solo/summary.json" -Raw | ConvertFrom-Json).evaluation
python -X utf8 examples/paper-review/run_revisions.py --evaluation $accepted --output "$out/team"
```

`run_case.py --baseline <旧结果中的 evaluation 路径>` 可复用旧输入和验收。`--prepare-only` 只生成案例。把整个 `inputs` 目录放到使用 `paper_reviewer` 的工作流包内，并在 `validation.plan.json` 为该模板列出案例，即可从桌面评测选择。

复审实验由固定协调器驱动 ForChat 原生派发。它对比每一版都新建审稿 worker 和用 `send_worker` 唤醒同一个审稿 worker。三版采用相同证据与同一判分函数。协调器会核对本轮稿件、报告编号和附件哈希，确认最后一版消除了反例才收口。离线验收回归可用 `python -m pytest -q tests/test_paper_review_fixture.py`。

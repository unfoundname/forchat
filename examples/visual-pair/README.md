# 视觉 worker 固定案例

两份自有工作台页面在同一状态和 320 × 240 的视口中渲染。候选页把 `#status` 下移 12 像素，并插入一个透明节点。浏览器独立读取元素的位置，冻结截图的实际像素差为 2.50%。

- `visual_critic` 使用冻结截图和 `image_diff`。验收阈值为 1%，正确的候选判定为 FAIL。
- `layout_inspector` 使用 `layout_diff` 测量指定元素。验收阈值为 4 像素，正确的候选判定也为 FAIL。

评测同时检查实际工具回执、`review.json` 和只读输入。先运行本地回归，再通过 ForChat 的评测入口使用已配置的模型运行两个模板。需要 Pillow、Playwright 和 Chromium 或 Edge。每次实跑选用新的输出目录。

```powershell
python -m pytest -q tests/test_visual_scope.py
python -X utf8 examples/visual-pair/run_case.py --repeat 2 --output .runs/visual-pair-check
```

修改模板后可加 `--baseline .runs/visual-pair-check` 并指定新输出目录。复测沿用原模型条件、输入和视口。布局案例还会使用原本地端口，保持两条 URL 一致。

## 整包验收案例

`run_team.py` 使用同源冻结图组成三个页面。一个有可测偏差，一个像素相同，一个缺参考。ForChat 加载实际的 `ui_acceptance`、`visual_critic` 和 `fixer` 模板，派发和汇合由验收 worker 执行。独立评测核对机器检查、两个 critic 的回执与附件、整包结论、缺参考的预检记录，以及实际并发和返修请求。

```powershell
python -X utf8 examples/visual-pair/run_team.py --output .runs/visual-team-check
```

整包结论为 `FAIL`，同时保留缺少参考页的原因。使用 `--baseline` 沿用冻结的基准文件。`--definition` 可加载这个案例旧样本的 `resolved-workflow.json`，在同一测试守卫下重放旧模板。

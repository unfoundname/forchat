# 通用前端复刻

用自有或已获授权的截图、页面规格和样本数据构建纯前端。协调 worker 按冻结清单并发派发。切片 worker 交付本轮实际改动的文件，验收 worker 对同一文件版本运行浏览器检查。整合 worker 凭有效回执开工，生成包含已验收文件哈希的 `delivery.json`。页面可本地静态预览。

## 运行随包案例

随包的原创「外景片单」用本地 JSON 和本地照片，覆盖首页搜索、分类、轮播、排行、分页、详情、收藏和移动端布局。桌面端在 **市场 → 通用前端复刻 → 验证** 使用单 worker 或整包验收。CLI 使用同一组检查。

```powershell
python -m pip install -e ".[browser,llm]"
python -m playwright install chromium
python -X utf8 -m forchat --validate-workflow examples/workflows/frontend-reconstruction --output .runs/frontend-validation
```

整包评测先单独验证实现和验收 worker，再按 `example.slices.json` 并行构建页面结构、前端数据模块和交互脚本。案例使用冻结的原创样式 `theme.css`。验收返回页面源码目录、报告、逐项检查及实际 worker 时间线。将结果里团队评测尝试的 `workspace` 目录用下面的命令预览。

```powershell
python -m http.server 8080 --bind 127.0.0.1 --directory <workspace>
```

## 换成自己的页面

在输入工作区放页面规格、参考图、交互状态与样本数据，按独立文件拆成最多四个切片。下面的声明为每个切片指定参考、产物和任务。也可附上可在工作区运行的 `acceptance`，参数与 `run_checks` 相同。生成清单时会锁定检查脚本和基准文件的哈希，并把所有切片产物加入候选范围。工作流在运行开始时冻结验收参数，包括每项超时。整合 worker 开工前，宿主按同一声明核对回执。

```json
{
  "slices": [
    {
      "task": "按 brief.md 和 desktop.png 完成页面结构。只写 index.html。",
      "inputs": ["brief.md", "desktop.png"],
      "outputs": ["index.html"]
    }
  ]
}
```

运行 `python examples/workflows/frontend-reconstruction/prepare_inputs.py <工作区> <切片声明.json>` 生成 `intake.json` 和带哈希的派发清单。复制工作流包，把准备好的文件放在新团队案例的 `seed/`，案例任务指定“按 intake.json 派发”。在 `validation.plan.json` 的 `integration` 里登记该案例，为新页面的布局、视觉和交互编写独立检查。可继续使用桌面或 CLI 的 **整包验收** 入口。

需要审美复核时，在切片声明中同时提供 `acceptance` 和 `visual_review`。后者是工作区内的场景清单相对路径。清单描述要对照的路由、视口、数据和交互状态，参考图列入 `acceptance.baseline_files`，浏览器检查脚本列入 `acceptance.checks` 并保存实际状态截图。准备脚本把场景清单加入验收基准，并以 `{path, sha256}` 传给独立验收 worker。开启 `FORCHAT_VISION=1` 并使用支持图片输入的模型。整合凭机器检查和视觉复核均通过的报告开工。

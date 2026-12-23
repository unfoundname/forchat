# 批量项目交付

`project-delivery` 对每个项目执行同一组工作阶段。项目提交为独立运行，使用自己的工作区、预算和验收回执。协调 worker 消费项目的冻结派发计划。实现 worker 交付各自声明的输出。可复用的 `project_verification` 模板执行固定验收。整合 worker 拿到覆盖最终候选的回执后，通过 `write_delivery_manifest` 生成 `delivery.json`。交付阶段和部署要求见 [自动交付闭环](../../../docs/autonomous-delivery.md)。

## 提交项目清单

批次清单的 `version` 为 `1`。`workflow` 指向一个含 `workflow.json` 的目录。`projects` 至少包含两个项目，每项有 `id`、`goal` 和 `seed`。项目 ID 必须唯一，大小写变体视为同一 ID。`workflow` 和 `seed` 都用清单所在目录下的相对 `path` 和由 `forchat.run_batch.tree_sha256` 生成的 `sha256` 指定。项目 `seed` 下的 `intake.json` 声明 `outputs`、`acceptance_inputs` 和 `acceptance`，可选的 `manifest` 指向一份带 SHA-256 的实现派发计划。`acceptance` 使用固定的 `checks`、`candidate_files`、`baseline_files` 和 `timeout_seconds`。

批次可通过 `publication` 声明整合模板和清单路径。本例使用 `{"template":"integration","manifest":"delivery.json"}`。启用后，批次需要整合报告、当前回执和清单相互匹配，才记该项目为交付成功。

各项目可以在冻结工作流前按实际规模配置 `limits.max_wall_seconds` 和 worker 的 `budget.wall_seconds`。省略时使用现有运行时默认值。`wait_workers` 的等待窗口表示负责人本次何时返回，父 worker 可按实际进展继续等待。

将清单文件本身的 SHA-256 随命令提交。在 PowerShell 中可以这样运行。

```powershell
python -m examples.workflows.project-delivery.prepare_examples .runs/demo-batch --offline
$batchDigest = (Get-FileHash -LiteralPath .runs/demo-batch/batch.json -Algorithm SHA256).Hash.ToLowerInvariant()
python -m forchat --batch submit .runs/demo-batch/batch.json --sha256 $batchDigest --jobs 2
python -m forchat --batch status <batch-id>
python -m forchat --batch retry <batch-id> <project-id>
```

提交会等到该批的项目运行进入终态，并打印各项目的运行 ID。`retry` 可对已有冻结输入且状态为 `failed`、`partial`、`interrupted` 或 `cancelled` 的项目发起新运行，复用该项目的冻结输入并保留旧运行记录。子运行继续出现在「运行」列表。一个项目的 `delivery.json` 与其他项目独立。

准备器的 `--offline` 生成一个独立页面实现题和一个故意损坏动效的候选，用同一条工作流检验两种结果。批次的 `submit` 和 `retry` 仍使用正常配置的模型服务，运行前需要设置 API 凭据。`status` 读取已有运行记录。

要扩展已交付的 Conduit 或《外景片单》，把对应运行的 `workspace` 分别传给 `--conduit` 和 `--catalog`。准备器复制并核对原交付清单中的文件。新运行重验已有功能和导览抽屉，动效证据按轮次保存在 `workspace/.forchat-evidence/`。浏览器检查需要 Python Playwright、支持的 Chromium 浏览器和 Pillow。

## 浏览器交互与视觉回归

需要视觉交付时，`intake.visual_review` 用 `{path, sha256}` 锁定场景清单。每个场景声明路由、视口、测试数据、前置状态、控件与动作、预期结果和允许的边框或焦点。硬性场景必须由 `intake.acceptance.checks` 中的浏览器脚本覆盖。把清单、参考图和测试配置写入 `baseline_files`，把页面、样式、脚本及其他实际交付文件写入 `candidate_files`。同状态的新旧页面截图可与带时间分镜一起复核。

动效脚本复用 `forchat.tools.page_interact.capture_motion`。例如 `{"at":"throughout","property":"border_width","max":0}` 可检查动效期间该元素是否出现边框。另用键盘操作检查设计允许的焦点。脚本保存原始帧、`motion.json` 和拼图，验收 worker 先检查摘要和分组拼图，再按需查看原图。

`forchat.tools.visual_reuse` 为每个场景计算复用键，对照已锁定 SHA-256 的上次 PASS 和完整证据。键绑定检查脚本、参考、依赖路径及内容、浏览器版本、视口、输入数据和运行设置。允许复用的项目应提供真实依赖及环境指纹。少一项或发生变化就重验。

抽屉示例支持可选冻结参数 `--visual-proof-config visual-proof.json`。配置的 `fonts_manifest` 指向当前浏览器环境的字体版本清单。`data_files` 指向确定性测试输入。`previous` 可填以视口宽度为键的上次 PASS 文件 `{path, sha256}`。把配置与字体、数据文件纳入验收基线。把已通过的记录及原始帧以原相对路径带入本次工作区。新记录落在 `reports/visual-proof/`，复用会打印 `REUSED` 和来源路径。

## 封面依赖

有书籍、小说、视频等作品封面的项目，在 `intake.json` 额外声明两项。

- `cover_acceptance` 使用与 `acceptance` 相同的检查结构。运行开始时冻结脚本、参数和基准。把核验清单及真实封面文件列为 `candidate_files`，通过检查的文件才能进入这一批封面交付。独立复核核对作品和版本、真实封面身份、来源及可复用许可。
- `cover_dispatch` 列出依赖封面的工作及其派发字段。负责人通过 `cover_verification` 取得回执后，在派发 `cover_implementation` 时附上回执。宿主要求它与 `cover_acceptance` 匹配，并自动把回执里的文件和 SHA-256 加入必需输入。普通 `manifest` 仍可派发素材采集或无需封面的实现。

ForChat 可先自行确定作品、候选路径与检查方式，再冻结交付输入。缺图或授权无法核验时，可换用其他合规作品。正式页面和临时预览均不使用替代封面。整体验收检查浏览器实际加载的封面与通过核验的原件相符，最终候选清单也应包含使用的封面和来源清单。

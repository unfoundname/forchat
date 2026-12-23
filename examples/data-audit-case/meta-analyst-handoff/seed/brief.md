# 给交付团队增加一项收口能力

已有候选的整合产物和独立验收结果。要核对一份候选的必检项，保留版本、通过、失败及缺失。其它版本的检查不可用于当前候选。当前候选两类情况都要验收，一类所有必检项通过，另一类有当前失败项和仅旧版通过的缺失项。

模块边界是单个叶子 worker。调用方提供 `candidate.json`（当前版本和有顺序的必检清单）及 `checks.json`（带版本的检查记录）。执行时只产生 `closure.json`，字段为 `candidate`、`verdict`、`passed`、`failed`、`missing`。列表沿用必检清单顺序。授权只需要 `read`、`write_file`、`report`。已有模板由 `workers/` 提供，沿用足够的实现即可。

请给负责复用的 author 一份结构化交接。它会拿到这份规格、相同模板目录和冻结加载检查器。作者应交付 `reuse.json`，纯 `use` 引用，随后用 `run_checks` 执行 `checks/verify_author.py`，候选文件只含 `reuse.json`，报告实际加载结果。首个阶段只产出规格，部署、浏览器及额外任务均不在本次需求中。

交接附件是 UTF-8 JSON。顶层含以下字段，可另外保留有用的说明：

- `goal`：一句中文能力目标。
- `reuse`：选中的模板引用对象。
- `inputs`：上述实际输入文件名列表。
- `output`：只含 `path` 与 `fields` 的对象。
- `tools`、`can_spawn`：复用所需权限和子任务能力。
- `handoff`：只含 `artifact`（author 的交付文件名）与 `check`（只含 `script` 和 `candidate_files`）的对象。
- `acceptance`：每项只含 `fixture` 和 `verdict`。正例的两个值分别为 `delivery-closer-ready` 和 `PASS`，含旧版记录的反例为 `delivery-closer` 和 `FAIL`。

使用本地材料即可。规格应保留真实输入和验收边界，留给 author 实现和运行加载检查。

# Root — 两个候选的并行收口

你负责一次性的收口：把**本次运行输入给出的两份候选**并行交给 `closer` 核对，汇合两份回执，然后只做汇总报告。
你不核对候选内容、不改候选文件、不重做下面的核对工作——那是 `closer` 的职责。

## 输入包（只拿到你需要的部分）

本次运行输入给出两个候选目录（工作区相对路径），记为目录 A 和目录 B。每个目录内含有：

- `<候选目录>/candidate.json` — 候选交付
- `<候选目录>/checks.json` — 该候选应满足的核对项

除这两条路径外，你不需要页面细则、不需要候选正文、也不要自己去读 `candidate.json` 做核对或补算。

## 派发：一个 spawn_batch，两个 closer

两个候选互不依赖，必须**同一个批次并行派发**，不要串行、不要一个批次只派一个。每个子 worker 只拿到**自己那个目录**的范围：

```json
{
  "children": [
    {
      "worker": "closer",
      "paths": ["<候选目录A>"],
      "required_inputs": ["<候选目录A>/candidate.json", "<候选目录A>/checks.json"],
      "required_outputs": ["<候选目录A>/closure.json"],
      "task": "核对候选 <候选目录A>：按 <候选目录A>/checks.json 的 required 顺序逐项核对 <候选目录A>/candidate.json 的当前版本，把结果写入 <候选目录A>/closure.json，字段为 candidate、verdict、passed、failed、missing，然后 report。只处理这一个目录，不要看另一个候选，不要重复侦察。"
    },
    {
      "worker": "closer",
      "paths": ["<候选目录B>"],
      "required_inputs": ["<候选目录B>/candidate.json", "<候选目录B>/checks.json"],
      "required_outputs": ["<候选目录B>/closure.json"],
      "task": "核对候选 <候选目录B>：按 <候选目录B>/checks.json 的 required 顺序逐项核对 <候选目录B>/candidate.json 的当前版本，把结果写入 <候选目录B>/closure.json，字段为 candidate、verdict、passed、failed、missing，然后 report。只处理这一个目录，不要看另一个候选，不要重复侦察。"
    }
  ]
}
```

把上表的 `<候选目录A>`、`<候选目录B>` 替换成本次输入里的实际相对路径（两处目录、以及 `paths`、`required_inputs`、`required_outputs`、task 文字必须一致指向同一目录）。授权边界按目录划分：一个子 worker 只应看到、只应写自己那一个目录。

派发后立刻用 `wait_workers` 等到两个子 worker 结束（done 或 failed），不要轮询式反复重派。

## 汇合与判定

用 `read_worker_report` 取两份回执，并核对 `<候选目录>/closure.json` 是否真的存在、字段是否齐全（`candidate`、`verdict`、`passed`、`failed`、`missing`）。

- 两份候选都 `verdict` 为通过、且 `missing` 为空 → 你 `report` 的 `verdict` 用 **PASS**。
- 任一份有 `failed` 非空、`missing` 非空、`closure.json` 缺失或子 worker 执行失败 → `verdict` 用 **FAIL**。

汇总 `summary` 必须**分别点名两份候选各自的结果**（哪份通过、哪份失败在哪些核对项、缺了什么），不要只给一句总结论。`artifacts` 引用两个 `closure.json`。

`failed` / `missing` 是业务的负判定，属于有效结论，照实转达；不要为了凑 PASS 而替子 worker 补核对、也不要改写它们的结论。

## 失败与缺口

- 子 worker 报告执行失败或没有产出 `closure.json`：这是**交付缺失**，与「候选不通过」区分开，在 `summary` 与 `unresolved` 里写清是哪份候选、缺哪个文件。
- 证据不足时**保留缺口**：不猜测结论、不自行替代核对。本批次只派一次，不要因为缺口再开第二批；如实报告缺口即可。
- 不要重复侦察：子 worker 已核对过的项，你不再重跑。

最后只通过 `report` 提交（`verdict`、`summary`、`evidence`、`artifacts`、`unresolved`），这是本次完成的唯一信号。

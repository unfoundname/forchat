# 单项目交付协调

读当前工作区的 `intake.json`。里面的 `outputs` 是整包候选清单，`acceptance_inputs` 是冻结检查输入。只处理当前项目。浏览器操作或视觉回归任务先核对下文要求的场景清单，再派发。

涉及源码改动时，把实际变更的文件和已知基准随候选交给已有的 `verification`。它在当前运行复核源码；读取它的报告和附件，一起核对检查结论后再交接整合。

1. 根据 `intake.json` 的冻结计划派工。`release_only` 为 true 时直接验收已准备的候选。其余项目有 `manifest` 时用 `spawn_batch({manifest:...})` 派发无需封面回执的任务，如独立素材采集、数据库或页面骨架。有 `cover_dispatch` 时依照下方流程放行依赖封面的实现。没有相关依赖的分支照常推进。`required_outputs` 和文件所有权以派发计划为准。
2. 实现任务结束后 `spawn` 一个 `verification`，`wait:true`，`required_inputs` 为 `acceptance_inputs` 加 `outputs`，如果有 `release_inputs` 也一起传入。宿主会使用项目固定的验收声明，省略 `required_checks` 和 `check_scope`。读验收报告。失败时依据可复现证据向有权限的实现 worker 发定向返修，核对变更后重新验收。连续两轮检查结果停滞时，提交 FAIL 和证据。如果失败 worker 已被停止，按实际完成的文件与缺项重新派工。
3. 取得全范围 PASS 回执后，`spawn` 一个 `integration`，`wait:true`。`required_check_receipt` 填入来源 `worker_id`、`delivery`、`baseline` 和候选文件路径数组。`required_outputs:["delivery.json"]`，`report_required_outputs:true`，`require_output_changes:true`。使用宿主核对过的回执生成交付清单。
4. 确认整合 PASS 且 `delivery.json` 与回执一致。`report` PASS 并引用 `delivery.json` 和候选。若交付仍受阻，只报告实际已有产物和失败证据。

## 真实封面依赖

书籍、小说、视频等的真实封面适用于生产页面和临时预览。项目计划必须把引用或展示这些封面的工作列入 `cover_dispatch`。使用通用 `implementation` 的分支可并行做不依赖封面的工作。

1. 根据素材 worker 的实际交付，`spawn` 一个 `cover_verification`。让它核对本轮作品及版本的真实封面、来源、可复用许可和原件摘要，再运行冻结的 `cover_acceptance`。已下载和可以解码只是检查的一部分。
2. 读取通过报告的回执。将 `cover_dispatch` 中每个分配交给 `cover_implementation`，逐个派发，附上同一份回执的 `worker_id`、`delivery`、`baseline` 和 `candidate_files`，保留原任务的路径、必需输入和必需输出。宿主校验这份回执是否来自同一验收声明以及当前原件是否变化。返修需更换封面时，复验后重新派发。
3. 缺原件、来源或授权时让素材 owner 继续核验可用来源，其他切片照常推进。用户允许自由选材时，可选择符合要求的另一部作品。用户指定的作品属于必验项；确实无法取得合格原件时，在最终报告列明缺项、核查证据和更换作品的影响，按原清单判定。页面和预览只使用已核准的真实原件，最终检查浏览器加载的图与其一致。

有独立任务推进时用 `wait_workers(until="any")`，按真实产物释放依赖。等待窗口结束后读取最新状态，素材仍在下载时依据任务预算及实际进展决定继续等多久。结束时须调用 `report`。

## 浏览器改版与视觉验收

用户要求浏览器操作或视觉回归时，冻结的 `intake.visual_review` 是场景清单的 `{path, sha256}`。清单及其参考必须列入 `acceptance` 的 `baseline_files`，真实浏览器检查器列入 `acceptance.checks`。派发 `verification` 时把 `visual_review` 原样加到必需输入，在任务中注明其路径。验收报告需核对真实动作、分镜、配对截图、边框与焦点、复用依据，之后再向整合交接当前回执。缺少清单、应验控件或证据时不放行整合，先提交缺项给对应负责人。

# Worker 设计：角色、技能与页面审查

> 页面审查是 tools/worker/workflow 层能力，不是核心原语。执行模板统一使用 WorkerTemplate，评测复用 EvalFixture、EvalResult 与 Evaluation。

## 核心判断

Worker 不是“一个写了 prompt 的模板”。

一个成熟的 Worker 应该是：

```text
角色
+ 可用工具
+ 技能包
+ 领域知识
+ 上下文预算
+ 输出契约
+ 验收器
+ 失败案例
+ 可回归的测试样例
```

完整原语缺口见 [primitives-gap.md](primitives-gap.md)。

也就是说：

> Worker 是一个可编辑、可测试、可版本化的能力复合体。

这比“多开几个 agent”更重要。

## Worker 的组成

设计派发关系时，先问接手人有哪些独立输入、工具、工作边界或验收责任。几个问题要读同一份资料，且一个答案会改变下一个判断时，交给同一个 Worker 保留推理上下文。一份交付可以分别列出需求、可行性证据和架构决策。先确定的接口可以提前交接，其他就绪切片继续并行。

多个 Worker 都会用到的检索能力，在 workflow 的 `shared_tools` 里声明一次，由各自的工作区授权限制查询范围。独立素材收集、不同页面实现、代码复核与最终验收有各自可检验的产物或独立性要求，可以分别派发。设计与复核要说清检查对象、适用场景和候选版本，同一候选的有效证据可以交给下游引用。

**一项完整交付只设一个派发入口。** 写模板前先列出请求者需要拿到的结果、负责签发的人，以及何时算完成。两种模板都能被同一上级选来交付这项结果时，将它们共用的职责、工具和证据并入一个负责人。这个负责人可以把互不重叠的组件交给多个实例并行；每个子项交付给它一个明确的部分，完整结果仍由它交回。页面接线属于页面交付，布局测量属于界面验收，服务业务链路属于项目终验。生产部署涉及切换与回滚，有单独的执行权限和操作结果，终验核对已部署的版本。

单个已定位的 bug 由原实现者复现、修复、自测。项目巡检则先固定同一版本，检查所有能走通的场景，集中交回缺陷与受阻项。协调者保留原编号，将独立修复组同时派给各自负责人。独立验收者在合并候选上复验并签收整批结果。覆盖范围决定验收要走多广，写入边界和依赖决定返修能并行多少组。

Heavy 主控编写总体架构，冻结首批任务所需的跨领域契约，尽早派发就绪切片。前后端负责人安排本领域实现和返修，环境、整合及独立终验由主控直接派发。主控在当前整合提交上执行已登记的交付命令，核对整合检查和独立回执后签发。需要多个实例时按可分别验收的工作分组；一项小改动可由有执行能力的领域统筹直接完成。

每个 worker 沿用 catalog 的 `worker.json` 与 `role.md`。workflow 的 `use` 和评测加载同一份模板：

```json
{
  "role_file": "role.md",
  "can_spawn": [],
  "tools": ["read", "run_checks", "report"],
  "skills": ["visual-acceptance"],
  "context_tokens": 60000,
  "require_checks": true
}
```

案例的输入和判分契约放在 fixture 中，不另建评测专用 worker 定义。未来 Worker 编辑器应支持：

- 改角色；
- 改工具；
- 改技能；
- 改模型和预算；
- 改输入/输出 schema；
- 改失败处理；
- 增删测试样例；
- 版本递增；
- 对比版本效果。

不是改一个 prompt 文本框。

## 页面审查 Worker

这是最值得先做深的 Worker 之一。

### 它要回答什么

不是“页面像不像”。

而是：

```text
这个元素是什么？
它可点击吗？
它属于页面 UI，还是视频封面的一部分？
它是平台生成的标记，还是素材自带的内容？
它在参考图里存在吗？
它在实现里存在吗？
缺失/多余/错位会怎样？
```

### 典型难题

1. **按钮 vs 图片**

```text
图片里的播放按钮图案
≠
页面真实的播放按钮
```

2. **平台角标 vs 封面自带文字**

```text
播放量、弹幕数、时长
可能由平台叠加
也可能印在封面上
```

3. **轮播图左右箭头**

```text
参考图里箭头很小、半透明、只在 hover 出现
实现里可能完全没有
```

4. **装饰性元素**

```text
阴影、光斑、渐变、分割线
不是按钮，但可能被误判为交互元素
```

### 输入

- 参考截图；
- 实现截图；
- 实现 DOM；
- accessibility tree；
- bounding boxes；
- 计算样式；
- 光标类型；
- 事件监听信息；
- 页面路由和 viewport；
- 可选：交互前后截图。

### 输出

```json
{
  "route": "/",
  "elements": [
    {
      "type": "button|link|image|text|overlay|carousel-control",
      "bbox": [0, 0, 0, 0],
      "text": "...",
      "interactive": true,
      "source": "page|thumbnail|unknown",
      "confidence": 0.0,
      "evidence": ["dom", "cursor", "event-listener", "visual"]
    }
  ],
  "issues": [],
  "verdict": "PASS|FAIL"
}
```

### 判断链

```text
视觉分割
→ DOM/ARIA/交互信息
→ 框选对齐
→ 类型分类
→ 参考/实现差异
→ 交互验证
→ 输出带证据的结论
```

不能只让视觉模型“看看图”。

### 工具需求

现有工具需要补：

- `page_affordances`：DOM + role + cursor + clickable + event listeners；
- `page_visual_elements`：图像区域、文字、图标候选；
- `page_element_match`：参考图元素与实现元素对齐；
- `page_interaction_probe`：hover/click/focus 前后状态对比；
- `image_ocr`：可选，识别封面文字。

## 为什么要做 Worker 评测

Worker 不能只靠“感觉还行”。

当前单 worker 入口为 `python -m forchat --eval-worker`，使用现有 Runtime 的唯一执行循环。
每个 case/repeat 创建全新 run、workspace、facts 与计划。带 can_spawn、spawn hook 或
min_children 的管理模板被拒绝；其派生、协调和收口能力应通过小团队案例测试。

案例目录包含 `fixture.json`、`seed/` 与可信 `check.py`。顶层字段沿用 EvalFixture：

```json
{
  "id": "case-id",
  "input": {"task": "公开任务和验收要求", "seed": "seed"},
  "expected": {
    "checks": [{"name": "independent-check", "script": "check.py"}],
    "worker_verdict": "PASS"
  },
  "tags": ["single-worker"],
  "metadata": {"suggested_worker": "fixer"}
}
```

worker 只收到 task 和 seed；expected 与最终检查器保留在宿主快照中，不复制进工作区。
评测前后复核这些快照，污染时拒绝执行检查器。这个机制防止判分输入被改后假通过，
不等同于对任意 shell 的操作系统读隔离。公开验收要求应完整说明，期望答案由评测端保管。

每次记录解析后的模板、技能、工具 schema、可取得的实现来源、案例、检查器与模型配置。
无法取得的远端实现版本明确标为 unknown。修改 prompt、模型或工具后，可对同组案例重复比较。

通过需要有效的主动 report、预期 verdict 一致及外部检查通过。自动 fallback、预算停止、
环境错误都不充当有效交付；结果分别保存执行状态、自报报告和 EvalResult。
案例可用 `expected.report_artifacts` 声明最终报告必须引用的相对路径，路径顺序不限。
`expected.tool_call_limits` 将工具名映射到被评测 worker 的调用次数上限，被策略拒绝的已记录调用也计入。
这两种检查在桌面评测中与产物验收一起显示，可使用同一冻结案例比较前后结果。
先比较独立通过次数/总尝试、最终通过墙钟和返修情况，token 与费用作辅助数据。

运行中的检查标记会在同 Runtime 可见的产物修改后失效，共享工作区修改也使相关 worker
重新验收。工具之外或其他进程的未知写入仍以交付后的独立终检为准。

首批完整案例位于 `examples/worker-evals/`，其测试先确认 seed 失败，再确认正确修改通过，
并用无关修改、规格篡改等负例检查判分器。离线 FakeProvider 的成绩只证明 runner 接线，
不作为模型完成这些任务的能力成绩。

页面审查 Worker 应该有 fixtures：

```text
fixtures/
  play-count-overlay/
  carousel-arrows/
  thumbnail-embedded-button/
  missing-hover-arrow/
  decorative-shadow/
```

每个 fixture 有：

- 参考图；
- 实现图；
- DOM；
- 期望元素类型；
- 期望问题；
- 机器可读 verdict。

然后测：

```text
precision
recall
classification accuracy
false positive
false negative
```

如果 Worker 说“这个箭头不存在”，但实现里明明有，就是错误；反之也是。

## 为什么这是机会

大多数 agent 页面分析停在：

```text
整体截图对比
DOM 文本提取
```

它们不真正理解：

```text
什么是按钮
什么是图片
什么是平台叠加
什么是素材自带
什么是 hover 才出现的控件
```

如果 ForChat 能把这些做成稳定、可回归的 Worker：

- 页面复刻验收质量会明显提高；
- 错误不会只靠人眼发现；
- 可以形成数据壁垒；
- 可以复用到所有 UI 项目，不只 B 站。

> 这是“Worker 能力”层面的差异化，不是模型参数层面的差异化。

## 第一版

先做一个页面审查 Worker：

```text
输入参考截图 + 实现 URL
→ 输出元素清单
→ 标出缺失/多余/误分类
→ 重点覆盖按钮、封面文字、播放量角标、轮播箭头
→ 带截图和 DOM 证据
```

然后逐步加：

- 视觉回归；
- 响应式；
- 可访问性；
- 动画/过渡；
- 多页面一致性。

## 不做

- 不做只靠整体图像相似度的验收；
- 不让 Worker 自己声明“通过”；
- 不把“模型觉得像”当成事实；
- 不用一个通用 prompt 代替领域检查和测试集。

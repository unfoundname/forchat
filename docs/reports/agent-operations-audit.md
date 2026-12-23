# Agent 操作审计：并发、绕圈、断尾与浪费

数据源：`.runs` 全部 run，`docs/timeline/timeline-data.json`，以及 heavy run 的 tool 明细。

## 1. 总览

```text
可测 run          127
done              55
failed            18
running/stale     49
killed             4
aborted            1
```

`running/stale` 多数是历史最小 run 或异常中断留下的，不应继续当作“在跑”。

## 2. Heavy run 并发与尾部

| run | 状态 | 墙钟 | peak | median | 后 20% 平均活跃 | 后半段 ≤2 人占比 |
|---|---|---:|---:|---:|---:|---:|
| heavy-20261108-082408 | done | 8.58h | 24 | 3 | 1.5 | 53.3% |
| heavy-20261110-230739 | done | 6.46h | 21 | 3 | 2.4 | 53.7% |
| heavy-20261111-094622 | done | 6.36h | 35 | 3 | 2.2 | 37.3% |
| heavy-20261112-090821 | stale | 4.21h | 37 | 2 | 2.0 | **89.7%** |
| heavy-20261112-134152 | failed | 3.05h | 29 | 7 | 5.2 | 0.0% |
| heavy-20261111-195650 | done | 2.23h | 34 | 9 | 2.8 | 30.1% |

结论：

- **创建了很多 worker，但实际并发很低**：中位数只有 2–3 个活跃 worker；
- 峰值 21–37 只出现在短窗口；
- 后半段经常退化成 1–2 个 worker，最长有 run 的 **89.7% 后半段时间**只有 ≤2 个活跃；
- 时长不是被计算量撑起来的，是被 **等待、单 worker 磨、尾部验收/修复** 撑起来的。

## 3. Worker 结构

全量模板 worker 数：

```text
fixer             691
ui_component      489
ui_acceptance     131
frontend          107
ui_page_lead      100
root               87
visual_critic      86
coder              77
reviewer           51
coordinator        41
ui_page_assembler  41
backend            40
ui_planner         31
```

Heavy 模板分布：

```text
fixer             430
ui_component      286
ui_acceptance      51
ui_page_lead       46
visual_critic      45
ui_page_assembler  36
backend            34
```

问题不是“没有 fixer”，而是：

- fixer 数量远大于实现 worker；
- 很多 fixer 在同几个文件、同一页反复出现；
- 一个 acceptance 可以跑 117 轮、300+ messages，最后仍反复；
- 页面 lead 数量与实际页面数不匹配时，会出现一个 lead 串多页。

## 4. 工具层浪费

Heavy run 的 tool 统计（失败/异常标记是粗分类，用于找浪费点）：

| tool | calls | aggregate time | fail-ish |
|---|---:|---:|---:|
| run_command | 25,768 | 93,042s | 5,353 |
| run_shell | 7,444 | 24,631s | 1,070 |
| grep | 2,937 | 40,307s | 212 |
| report | 2,112 | 58s | **1,077** |
| read_image | 1,581 | 40s | 611 |
| image_validate | 786 | 87s | 283 |
| page_screenshot | 512 | 1,506s | 52 |
| wait_workers | 392 | 172,244s* | 27 |
| spawn | 709 | 62,048s* | 13 |

`*` 是多个 parent 的累计等待/派生时间，不能直接当 wall time。

最明显的浪费：

1. **report 反复被拒 1,077 次**：契约名/版本写错，worker 靠试错刷 report。
2. **read_image / image_validate 大量失败**：截图/文件路径没准备好就调用。
3. **grep/run_command 重试多**：worker 用 shell 反复找同一信息，而不是先读 plan/契约。
4. **wait_workers 累计 172k 秒**：parent 长时间等全部 worker，慢 worker 拖住整波。
5. **acceptance 单点长跑**：没有页面级并行和超时收口。

## 5. 为什么会中断

最近几次的失败原因不是模型“不想做”，而是：

```text
API 402 Insufficient Balance
server 进程中断，worker 恢复失败
run 目录没有 workflow 快照，无法 resume
单个 acceptance/fixer 拖太久
最后没有强制收口，tail 一直挂着
```

已修：

```text
settings BOM 导致 key 读不到
run 启动时没有 workflow 快照
异常 fallback verdict 写 PASS
report verdict 不区分 PARTIAL/FAIL
```

仍需补：

```text
API 余额启动预检
server watchdog / run 自动恢复
run 级 phase deadline
尾部低并发告警
```

## 6. 哪些可以并行

### 必须并行

```text
6 个页面 lead                6 个并发
每个页面 lead 的组件 worker   4–8 个并发
6 个页面 acceptance          6 个并发
defect manifest 分组 fixer   按文件/根因并发
```

### 可以重叠的阶段

```text
recon + asset_fetcher + ui_refs
contract + architect
backend 切片 + frontend shell
page assembler + page acceptance（每页独立）
页面修复 + 其它页面验收
integrator/E2E + 部署环境准备
```

### 不该并行

```text
多个 worker 同时改同一文件
多个 page lead 改共享 shell
同一个页面开多个 acceptance 各自改判据
未冻结契约就大规模实现
```

## 7. 怎样优化

### A. 阶段时间盒

```text
0–15m    brief + recon + refs + assets
15–30m   contract + architecture
30–75m   backend 切片 + frontend pages 并行
75–105m  页面 assembly + 6 页并行验收
105–120m defect 并行修复 + integration + deploy
```

到 1h45 停止扩范围；到 2h 必须输出 PASS/PARTIAL/FAIL。

### B. 尾部保护

- `wait_workers` 单次 ≤10 分钟；
- 返回未完成 worker 时，先处理已完成结果，继续下一波；
- 实现/验收阶段活跃 worker ≤2 持续 10 分钟：
  - 派生下一波；或
  - 替换慢 worker；或
  - 明确收口 PARTIAL。

### C. 验收改为页面波次

```text
page lead 完成一页
→ 立即 assembler
→ 立即该页 acceptance
→ 该页 defect manifest
→ 并行 fixer
→ 该页复验
```

不要等全站都写完才开始第一页验收。

### D. 修复分组

```text
一个 issue group = 一个页面 / 一个文件 / 一个根因
一个 group 一个 fixer
同一 fixer 最多 8 轮
连续两轮无改善 → 重新分诊
```

### E. 复用

- recon/refs/assets 落盘后跨轮复用，按 hash 判断；
- 同一页面参考、measured.json、chrome baseline 不重复采集；
- 同一文件多个 fixer 必须 dedupe/加 owner；
- report 前先 `read_contracts`，错误信息返回**当前可用契约名**（刚补）。

### F. 观测

- 每个 run 自动产出：阶段耗时、peak/median 并发、尾部低并发比、tool 失败率、重复文件修改次数；
- 尾部指标进入最终 verdict：低并发 + 无进展时不能继续写“完成”。

## 8. 结论

当前最大的损耗不是代码生成，而是：

```text
大量 worker 创建后，实际长期只有 1–2 个活跃
阶段串行，页面验收串行
fixer/report/read_image 重试
慢 worker 拖住 wait_workers
异常中断后没有恢复
```

优化方向：

```text
少开重复 fixer
多开页面/组件/验收的并行波
缩短等待
页面级收口
时间盒 + 尾部保护
复用参考/素材
把 report 和 API 余额前置检查
```

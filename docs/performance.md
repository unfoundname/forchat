# 性能基线

测试环境：Windows、Python 3.12、本机 loopback、FakeProvider（不含模型网络延迟）。

## Planner vs 新 Agent

| 路径 | 中位数 | 说明 |
|---|---:|---|
| 直接 Planner `/reply-stream` 到第一段 SSE | 0.39ms | 不含模型 |
| `RunManager.start()` 返回 | 1.27ms | 提交到预热线程池 |
| 新 run 到第一次 `_stream_round` | 3.2ms | 真正的执行入口 |
| 新 run 到 provider.stream 调用 | 3.3ms | 不含模型 |
| 新 run 到事件文件可读 | ~14ms | 文件可见/轮询观测，不等于执行开始 |

结论：**真正的调度差距约 2.5ms**，已经低于 10ms 目标。之前的 14ms 是把“事件文件什么时候被外部读到”误当成“agent 什么时候开始执行”了。

## 已做的优化

- 触发器从 JSON 全量重写改为 SQLite WAL；
- 事件、插件信任、Agent 状态分表；
- 事件按 `(plugin_id, dedupe_key)` 唯一约束去重；
- 事件表加 `(status, created_at)` 索引；
- workflow definition 按 `mtime + size` 缓存，避免每次启动重新读盘/解析；
- 启动时预热 `minimal` workflow definition；
- run 使用预热线程池（空闲线程复用，繁忙时弹性扩容）；
- EventLog 预创建事件文件，避免第一次写入再创建；
- EventLog 复用文件和锁句柄，避免每条事件反复 open/stat；
- EventLog 用内存 size 计数判断滚动，不再每条事件 stat；
- trigger 的 direct workflow 启动移到常驻 Agent 线程，HTTP ingest 不再同步启动 run；
- trigger 按 plugin 限制 pending 数，过载返回 HTTP 429；
- trigger 消费按 plugin 公平轮转，同一 plugin 内严格串行，避免单一来源饿死其他来源或乱序；
- worker 之间的 steering / 消息使用进程内 Mailbox，不走 HTTP 或事件日志往返；
- EventLog append 通过 in-process EventBus 唤醒 SSE，不再固定等 200ms；
- SSE tail 轮询从 200ms 降到 50ms（`FORCHAT_SSE_POLL` 可调，跨进程回退）；
- 插件 manifest 只在注册时 reload。

## EventLog 并发

50 个线程同时写 1000 条非关键事件：

| 模式 | 总耗时 | 单条 p95 |
|---|---:|---:|
| 同步 flush | 238ms | 49.5ms |
| `FORCHAT_EVENT_ASYNC=1` | 10.2ms | 0.004ms |

异步模式现在**默认开启**，只缓冲普通事件：

- `report` / `worker_done` / `run_finished` / `worker_created` / `worker_started` / `worker_error` / `tool_error` 等关键事件仍然同步 flush + fsync；
- 读事件（`read/query`）和关闭日志时会先 drain；
- 崩溃可能丢掉尚未 flush 的普通事件，但错误信息不会丢；
- 如需完全同步可设置 `FORCHAT_EVENT_ASYNC=0`。

## 真实 DeepSeek

使用真实 `DEEPSEEK_API_KEY`、`deepseek-flash`、极短 prompt：

```text
第一次 TTFT  3713ms   total 4466ms   prompt 34   completion 17   cost ≈ 0.000102
第二次 TTFT  1908ms   total 2332ms   prompt 34   completion 18   cost ≈ 0.000106
```

真实首 token 是秒级，ForChat 框架的约 3ms 启动开销基本可以忽略。

## 仍然主要耗时

```text
Runtime 初始化
第一次 round 的 prompt 组装
EventLog 文件可见性
SSE 轮询
Thread/Async 调度抖动
```

## 注意

- 真实 DeepSeek 首 token 通常是数百毫秒到数秒，2.5ms 的框架开销可以忽略；
- 这个基线不代表真实模型速度；
- 剩余 14ms 主要是事件文件/SSE 观测延迟，不是 run 启动延迟；如果 UI 需要更快看到事件，下一步应优化 SSE tail 轮询，而不是 Runtime。

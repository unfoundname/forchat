# Workflow 仓库卫生

## 核心判断

仓库卫生不是人的习惯问题，是 workflow 的验收问题。

一个会生成代码的 workflow，如果没有卫生阶段，它最终会把：

```text
临时探针脚本
调试输出
截图
运行产物
第三方样例
项目目录
.env / token
```

一起带进仓库。

这会直接破坏：

- 可审查性；
- clone 体积；
- 后续 agent 的上下文；
- 依赖和构建结果；
- 合并与回滚。

## Workflow 必须包含的卫生阶段

```text
1. baseline
   记录 git status / ignored files / 分支
2. generate
   只在授权 worktree/目录里生成
3. quarantine
   生成物先进临时目录或明确 artifact 目录
4. inspect
   检查未跟踪文件、大小、敏感文件名、二进制
5. clean
   删除临时探针、日志、截图、缓存
6. gate
   git diff --check、路径检查、敏感信息扫描、大小预算
7. report
   列出保留的产物、删除的产物、仍存在的例外
```

## 硬规则

- 不允许在 workflow 结尾执行 `git add -A`；
- 不允许把 `projects/`、`.runs/`、`.tmp/`、`release/` 提交进核心仓库；
- 生成物必须有目标目录和保留理由；
- 日志/截图/探针默认进 artifact，不入库；
- 大文件、二进制、依赖目录必须在 gate 阶段拦截；
- 删除操作必须在 report 里列出；
- 合并前要求 `git status` 干净或只剩已声明文件。

## 卫生也是验收

页面能打开、测试能通过，不代表交付合格。

```text
功能验收 PASS
+ 仓库卫生 PASS
= 可合并
```

卫生失败应该和测试失败一样阻断 release gate。

## 与 Workflow Authoring 的关系

Patch / Build / Repair 都应该带卫生检查：

```text
Build  → 新文件是否有归属
Patch  → 是否引入临时脚本
Repair → 是否为了修 bug 留下调试文件
Distill → 是否把会话里的临时路径/密钥带进来
```

## 第一版

- 在 workflow 模板里增加 `hygiene` check；
- 在 `run_checks` 中支持仓库卫生检查；
- 运行结束输出 `hygiene_report`；
- release gate 要求 hygiene 通过；
- 示例：B 站 benchmark、页面复刻、插件开发。

已提供工具：

```text
repo_hygiene
```

检查未跟踪文件、敏感文件名、diff whitespace，并把疑似生成物路径标出来。

Worker 模板可声明：

```json
"require_hygiene": true
```

`report` 前必须跑过一次 `repo_hygiene` 且结果为 `HYGIENE PASS`，否则报告被拒绝。

> 仓库卫生不是“开发者自己注意”，而是 workflow 必须交付的一部分。

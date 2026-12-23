# Session → Workflow：把对话经验变成 workflow

## 一句话

> 用户在一次长会话里已经做出过可用结果；ForChat 应该从这次会话中提炼出可重复的 workflow，而不是让用户下一次从零再聊一遍。

典型场景：

```text
用户在 Cursor / Claude Code / ForChat 里
和 agent 对话很久
改代码、跑测试、修问题
最终做出一个可用产品

下一次想做类似事情
→ 只能重新对话一遍
```

这不应该发生。

## 产品目标

```text
一次成功会话
→ 提炼经验
→ 生成 workflow 草稿
→ 自动验证
→ 得到 60 分的自动化版本
→ 通过 Patch / Repair 迭代到 70 / 80 / 90 分
```

不是承诺第一次就 90 分。

承诺的是：

```text
第一次可跑，达到原会话效果的大部分
后续每次失败都能改进 workflow
```

## 输入来源

### ForChat 自身

- session 消息；
- planner 讨论；
- brief；
- run 事件；
- worker reports；
- plans / notes / facts；
- contracts；
- artifacts；
- 测试命令和输出；
- 失败/重试记录。

### 外部工具

- Cursor / Claude Code 会话导出；
- shell 历史；
- git commit / diff；
- 测试日志；
- CI 记录；
- 浏览器 trace / 截图。

## 提炼流程

```text
会话
→ 清洗/脱敏
→ 分段（目标 / 决策 / 实现 / 验证 / 部署）
→ 识别可重复动作
→ 识别输入变量
→ 识别成功标准
→ 推断 worker 拓扑
→ 生成 workflow 包草稿
→ 自动验收
→ 版本化
```

## 需要提取什么

### 1. 目标

- 最初要做什么；
- 中间目标如何变化；
- 最终验收标准。

### 2. 决策

- 为什么选这个架构；
- 为什么改这个接口；
- 哪些方案被否决；
- 哪些约束是硬性的。

### 3. 动作

- 哪些命令是稳定步骤；
- 哪些操作是一次性调试；
- 哪些工具调用是必需的；
- 哪些路径/仓库/服务是输入。

### 4. 验收

- 跑过哪些测试；
- 哪些截图/E2E 证明结果；
- 哪些错误必须被拦住；
- 哪些是人工判断。

### 5. 变量

把一次会话中的具体值变成输入：

```text
固定值 → 输入参数
临时路径 → 配置
一次性 token → secret
具体项目名 → input
```

## Workflow 草稿

生成：

```text
workflows/<id>/
  workflow.json
  workflow.package.json
  prompts/
  example.input.json
  acceptance.py
  checks/
  docs.md
```

必须包含：

- 输入/输出；
- worker 拓扑；
- 工具和权限；
- 触发方式；
- checks；
- 示例输入；
- 失败处理。

## 初始 60 分策略

第一次自动生成只要求：

```text
能加载
能跑通 happy path
关键验收通过
```

不要求：

- 覆盖所有边界；
- 完全复现人的经验；
- 一次达到原会话质量。

然后：

```text
60 分 → 失败证据驱动 Patch
70 分 → 补检查/补 worker
80 分 → 优化上下文和工具
90 分 → 稳定自动化
```

## 质量评分

不要用“像不像原对话”评分。

应该用结果：

```text
页面验收通过率
E2E 通过率
API/DB 契约
构建/部署成功
错误恢复
人工返工次数
```

工作流版本记录：

```text
fidelity: 0.6 / 0.7 / 0.8 ...
source_session: ...
source_commit: ...
evidence: ...
```

## 安全和隐私

- 导入会话前脱敏；
- API key / token 不进入 workflow；
- 用户私有代码默认只本地处理；
- 不把会话原文上传到市场；
- 生成 workflow 时移除一次性敏感上下文；
- 用户可选择“只学步骤，不保留原始对话”。

## 与 Workflow Authoring 的关系

Session → Workflow 是 Authoring 的第三种入口：

```text
Build：从目标构建
Patch：细改已有
Repair：从失败回修
Distill：从成功会话提炼
```

最终都落到：

```text
workflow package + checks + evidence + version
```

## 第一版验收

```text
给一段真实成功会话
→ 生成 workflow 包
→ 用相同输入自动跑一遍
→ 产出结果和报告
→ 与原会话结果对比
→ 至少达到可接受的基础效果
```

不要求第一版全自动完善，但必须：

- 可加载；
- 可运行；
- 有检查和证据；
- 能继续 Patch/Repair。

## 不做什么

- 不承诺第一次自动达到 90 分；
- 不把整段对话直接塞进 prompt；
- 不把一次性调试步骤当成 workflow；
- 不把敏感数据带进 workflow；
- 不跳过验收直接发布。

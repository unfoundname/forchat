# Extensions

ForChat 的重型项目复刻需要三类本地能力：设计系统、代码审查、代码图谱。

三者都是本地 MCP stdio 服务，不依赖外部账号或 CDN。

```text
extensions/frontend_design/mcp_server.py
extensions/code_review/mcp_server.py
extensions/code_graph/mcp_server.py
```

## frontend_design

工具：

```text
mcp__frontend_design__design_tokens
mcp__frontend_design__layout_plan
mcp__frontend_design__component_checklist
```

输出：

- 色彩/字体/间距/圆角 token；
- 页面区块、栅格、断点；
- 组件与状态清单。

这是 ForChat 自己的确定性实现，不是复制某个第三方 skill 的内容。

Worker：

```text
workers/frontend_design/
```

## code_review

工具：

```text
mcp__code_review__review_diff
mcp__code_review__review_file
```

检查：

- 可能的密钥/token；
- debug 残留；
- TODO/FIXME；
- 超长行；
- 过大 diff。

Worker：

```text
workers/code_reviewer/
```

它仍然要求 `run_checks`，机器 review 不能替代测试。

## code_graph

工具：

```text
mcp__code_graph__symbols
mcp__code_graph__imports
mcp__code_graph__find_symbol
```

支持 Python AST 和 JS/TS 符号扫描。

Worker：

```text
workers/code_grapher/
```

## 配置

`mcp_servers.json` 默认连接三个服务：

```json
{
  "servers": [
    {"name": "frontend_design", "command": "python", "args": ["extensions/frontend_design/mcp_server.py"]},
    {"name": "code_review", "command": "python", "args": ["extensions/code_review/mcp_server.py"]},
    {"name": "code_graph", "command": "python", "args": ["extensions/code_graph/mcp_server.py"]}
  ]
}
```

## heavy workflow

Heavy 的主控将任务分给领域统筹。设计 MCP 由前端统筹下的设计模板使用，审查 MCP 由验收统筹按需派发的代码审查模板使用。CodeGraph 作为工作流共享工具，在每个 Worker 自己的工作区内查询。正式派发关系见 [Heavy 配置](../examples/workflows/heavy/workflow.json)。

当前官方 UI 质量包：

```text
extensions/ui_quality/
  extension.json
  workers/layout_inspector/
```

`layout_inspector` 专门查整页大图看不出的细小布局：

- 4/8px 网格漂移；
- 图标与文字基线；
- 按钮/输入框高度和圆角；
- 长标题截断；
- 图片比例/黑边；
- sticky header 遮挡；
- 横向滚动条；
- hover/focus 布局变化。

它要求用 `page_element_screenshot`、`layout_diff`、局部裁图，而不是只看整页截图。

worker catalog 会自动合并：

```text
workers/
extensions/*/workers/
```

所以安装官方扩展包后，heavy 可以直接 spawn `layout_inspector`。

## 打包

`build_sidecar.py` 会把以下内容带进 sidecar：

```text
examples/
extensions/
workers/
skills/
mcp_servers.json
```

sidecar 启动时连接 MCP；打包进去的 MCP 脚本通过 sidecar 可执行文件运行。

## find-skills

Installed for DSH globally via:

```bash
npx skills add vercel-labs/skills@find-skills -g -y
```

The same skill is copied into `skills/find-skills/` so ForChat workflows can load it.

Worker:

```text
extensions/official_workers/workers/skill_scout/
```

It searches the skill ecosystem, verifies source/install count, and reports candidates before installing anything.

## Pet Inbox

小宠物不再内置在核心侧栏。功能已移到：

```text
plugins/pet/
```

插件提供：

```text
pet_inbox(limit=20, status="")
pet_approve(event_id="evt-...")
```

核心只保留 trigger inbox/服务端原语；UI 和操作入口由插件提供。

## Paper Research

```text
extensions/paper/
```

论文研究 worker：

```text
paper_planner
cnki_scout
file_scout
insight_synth
doc_editor
citation_checker
paper_reviewer
```

本地文档 MCP 工具：

```text
mcp__paper__search_documents
mcp__paper__read_document
mcp__paper__document_outline
mcp__paper__replace_docx_text
```

Workflow 示例：

```text
examples/workflows/paper/
```

# Paper Research extension

论文研究工作台的第一批 worker。暂不提供完整 workflow，先把可复用能力落地。

## Workers

| worker | 职责 | 状态 |
|---|---|---|
| `paper_planner` | 研究问题、检索式、章节和里程碑 | 已实现 |
| `cnki_scout` | 知网/公开文献发现，区分 verified/metadata-only | 已实现，MCP 可后接 |
| `file_scout` | 本地 Markdown/TXT/DOCX/PDF 全文检索与 source cards | 已实现，最重要 |
| `insight_synth` | 主题、共识、分歧、空白、假设 | 已实现 |
| `doc_editor` | Markdown/DOCX 最小修改与备份 | 已实现 |
| `citation_checker` | 引用、DOI、作者年份一致性 | 已实现 |
| `paper_reviewer` | 方法/证据/论证/可复现性审稿 | 已实现 |

`paper_reviewer` 默认读取稿件和证据并交结构化审稿结果。需要执行可复现性检查的工作流，可在引用模板时追加 `run_checks`，并传入明确的检查项。

## Paper MCP

`extensions/paper/mcp_server.py` 提供：

```text
mcp__paper__search_documents
mcp__paper__read_document
mcp__paper__document_outline
mcp__paper__replace_docx_text
```

已经在 `mcp_servers.json` 注册。

DOCX 编辑使用 `paper` 可选依赖（`python -m pip install -e ".[paper]"`）。正文局部修改先取大纲，再把段落索引和大纲返回的文件哈希传给替换工具。工具只在命中并写入时创建恢复副本。首次副本使用 `.bak`，后续版本使用内容哈希后缀。全局多处替换需显式传入 `replace_all`。

## CNKI MCP

`cnki_scout` 的协议是：

1. 当前会话有 CNKI MCP 时优先使用；
2. 没有时用 `web_search` / `web_fetch`，不伪造知网全文；
3. 每条结果标记 `verified` / `metadata-only` / `unverified`。

把用户的 CNKI MCP 命令加入 `mcp_servers.json` 后即可直接接入；不要提交 token。

## Skills

- `research-synthesis` 已同步到 `skills/research-synthesis/`。

## 暂不做

完整论文 workflow、自动投稿、知网登录/验证码、付费全文抓取。

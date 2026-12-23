# 正文局部编辑验收

固定案例用 ForChat 实际装配的 `doc_editor` 和 Paper MCP 编辑自建 DOCX。独立验收只允许指定段落里的一处文字变更，并核对行内格式、超链接关系、同名历史段落、表格和备份原件。另一个案例的目标段落不存在，要求交出明确的 FAIL 并保留输入原样。

在仓库根目录运行。需要启用 `mcp_servers.json` 中的 `paper`，并在 MCP 使用的 Python 环境安装 `python-docx`。

```powershell
$env:FORCHAT_MODEL = 'deepseek-flash'
$out = ".runs/doc-editor-$(Get-Date -Format 'yyyyMMdd-HHmmss')"
python -X utf8 examples/doc-editor/run_case.py --output $out --repeat 2
python -X utf8 -m pytest -q tests/test_doc_editor_fixture.py
```

对照改前实验时，用 `--baseline <旧运行 summary.json 中的 evaluation 路径>` 复用同一份输入和验收脚本。每次测试的独立验收、报告、工具调用和编辑回执从输出目录的 `summary.json` 可查。离线回归额外检查空跑重试、旧版文件、歧义匹配和连续编辑的备份。

只生成案例用 `--prepare-only`。要在桌面端复用，把输出的整个 `inputs` 目录放到使用 `doc_editor` 的工作流包内，再在包的 `validation.plan.json` 为该模板加入两个案例。案例路径以命令输出为准，改成相对于包的路径。

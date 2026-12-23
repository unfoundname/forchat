# 本机发布与自动回退

这个适配器从已完成的 ForChat 运行读取独立验收回执和整合产物。它核对候选网页文件和验收摘要，复制精确版本，再原子切换本机 HTTP 服务的当前版本。

- 冻结检查 `release_check.py` 检查 `site/` 的入口和可公开文件范围。试点里故意放入的 `debug-log.txt` 只包含合成测试文字，用来验证非公开诊断产物的拦截。
- 通过回执必须精确覆盖 `site/` 的所有文件。发布前会再次核对复制后的文件摘要。
- 上线后实际请求首页和健康检查路径。每个响应带当前版本摘要。候选检查失败时切回原版，然后重新请求原版首页和健康检查。
- 记录写入发布目录的 `<site>/outcome.json`。三个结果分别为 `published`、`blocked` 和 `rolled_back`。

服务绑定到 `127.0.0.1`。发布包仅包含可公开的静态资源。命令行由宿主运行，worker 只接收冻结检查声明。

```powershell
$env:PYTHONPATH = (Get-Location).Path
python -X utf8 examples/workflows/secure-release/local_release.py seed --root .runs/local-release --site example --source <previous-static-folder>
python -X utf8 examples/workflows/secure-release/local_release.py serve --root .runs/local-release --port 5225
```

服务启动后，从另一个进程发布已完成的运行。前一版和预期通过的候选应包含 `health.html`。

```powershell
python -X utf8 examples/workflows/secure-release/local_release.py release --root .runs/local-release --site example --run-dir <actual-ForChat-run-dir> --port 5225 --expect published
python -X utf8 examples/workflows/secure-release/test_local_release.py
```

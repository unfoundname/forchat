# RealWorld / Conduit

这道题让 ForChat 从空工作区交付一个用 SQLite 持久化的内容社区。页面通过真实 HTTP API 注册、登录、发文、评论、收藏和关注。面向开发者的 [完整题目](seed/spec.md) 固定了数据库结构和 [RealWorld 上游接口版本](https://github.com/realworld-apps/realworld/tree/4248dbe042138a357578c15a655a38c12abba353)。

| Worker | 必须交付 |
| --- | --- |
| `data` | `schema.sql`、`seed.sql` |
| `api` | `server.py`、`api.py` |
| `frontend` | `index.html`、`style.css`、`app.js` |
| `verification` | 覆盖七份实现文件的通过回执，固定调用 `acceptance.py` |
| `integration` | `delivery.json`、`RUN.md` |

在 ForChat 根目录生成独立的工作流包，再用配置好的模型执行。验收端需要 Python Playwright 与本地 Chromium。

```powershell
python -m examples.workflows.realworld-conduit.prepare .runs/conduit-input
python -m forchat --workflow .runs/conduit-input/workflow.json "实现、验收并交付 Conduit 全栈应用。"
```

在运行的 `workspace` 目录内执行 `python acceptance.py` 可以独立复验。检查使用临时数据库和回环地址，浏览器分别验证桌面与手机注册和发文。任一检查失败都不会产生允许整合开工的回执。

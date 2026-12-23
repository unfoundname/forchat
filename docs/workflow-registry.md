# Workflow 注册表与 API

P0-02 第一版：把 Workflow 包汇总成可浏览、安装、启停、查询运行的目录。

## 存储

```text
源码目录/examples/workflows/       内置 workflow
应用数据目录/workflows/            用户安装 workflow
应用数据目录/workflow-state.json   启用状态
```

没有 `workflow.package.json` 的旧 workflow 仍会被扫描，归为 `uncategorized`。

## API

```text
GET  /workflows
GET  /workflows/<id>
GET  /workflows/<id>/runs
POST /workflows/install
POST /workflows/<id>/enable
POST /workflows/<id>/disable
```

### GET /workflows

```json
{
  "workflows": [
    {
      "id": "minimal",
      "name": "最小可运行 Workflow",
      "version": "1.0.0",
      "category": "starter",
      "builtin": true,
      "enabled": true,
      "inputs": {},
      "outputs": {},
      "triggers": ["manual"]
    }
  ],
  "errors": {}
}
```

### POST /workflows/install

```json
{"source": "D:/path/to/workflow-dir", "force": false}
```

源目录需包含 `workflow.package.json` 和 `workflow.json`。安装位置是应用数据目录下的 `workflows/<id>`。

### 运行记录

`GET /workflows/<id>/runs` 从 `RunManager` 的运行列表里过滤：

```text
<workflow-id>-<timestamp>-<suffix>
```

## 边界

- 当前安装是本地目录复制，不是远程市场下载；
- 没有签名和权限强制执行；
- 没有自动升级；
- 市场首版页面：`Workflow` 侧栏入口，支持列表、详情、启停、本地目录安装、运行历史。
- 远程市场、签名和评价是 P2。

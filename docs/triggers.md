# 自动化与触发器

在「你的 Dot」右上角打开「自动化」。选择浏览器、定时或外部消息，填写触发条件和执行动作。Dot 会话也可以根据描述起草规则，草稿可在同一页面调整和启用。

## 三个入口

- **浏览器**。在浏览器扩展页加载 `apps/browser-extension`。ForChat 默认使用本机 8011 端口，实际地址见规则里的「连接浏览器扩展」。浏览网页时从扩展选择规则，附上备注。视频可以携带播放位置、可读字幕和当前帧；支持直接下载的媒体可交给浏览器下载管理器。详见[浏览器扩展](../apps/browser-extension/README.md)。
- **定时**。按服务所在机器的本地时间每天或每个工作日触发。服务停止期间错过多个时点，恢复时合并补发最近一次。首次启用和重新启用均从下一次约定时间开始。
- **外部消息**。保存 Webhook 规则，复制专属接收地址和密钥。消息适配器以 JSON POST 到该地址，请求头使用 `X-ForChat-Hook-Key`。若服务本身启用了 Bearer 鉴权，还需提供服务凭据。想接钉钉时，在已有机器人应用启用 Stream 模式，在本机安装 `dingtalk-stream`，设置 `DINGTALK_CLIENT_ID`、`DINGTALK_CLIENT_SECRET`、`FORCHAT_HOOK_URL` 和 `FORCHAT_HOOK_KEY`，运行 `python apps/dingtalk-bridge/bridge.py`。连接器把机器人收到的文本投递给这条规则，以钉钉消息 ID 去重。[钉钉 Stream SDK](https://github.com/open-dingtalk/dingtalk-stream-sdk-python)

## 动作与记录

一条规则固定一个动作。收件箱保存事件；「交给 Dot」启动素材整理工作流，交付笔记并将运行关联到个人 Dot；「运行工作流」使用选定的已启用定义。新的浏览器规则和 Webhook 都由本地规则决定实际执行动作。对于后两者，运行工作区包含 `source/event.json`，附带画面按时间点索引到同目录下的图片。视觉输入取决于模型和 `FORCHAT_VISION` 配置。

「最近活动」可查看来源、备注、处理结果及对应运行。事件的 `done` 表示已收件或已派发，最终交付以运行结果和产物为准。试运行预览目标及路由，不发送事件。

## 规则接口

```text
GET  /triggers/rules
POST /triggers/rules
POST /triggers/rules/<id>
POST /triggers/rules/<id>/preview
POST /triggers/rules/<id>/key
GET  /triggers/browser-rules
POST /plugins/browser/ingest
POST /triggers/hooks/<id>
GET  /triggers/events
POST /triggers/events/<event_id>/approve
```

创建规则传入 `name`、`source`（browser、schedule 或 webhook）、`action`（inbox、dot 或 workflow），以及可选 `instruction`、`enabled`。定时使用 `time`（HH:MM）及 `weekdays_only`。工作流动作需提供 `workflow` ID。浏览器投递指定 `rule_id`。Webhook 文本可以使用 `{"type":"message","text":"整理这个想法","dedupe_key":"msg-123"}`。

## 插件与存储

原有插件可继续使用 `POST /plugins/<plugin_id>/ingest` 与 Python 的 `PluginClient.emit`。插件声明在 `plugins/<id>/plugin.json`，信任与自动执行由 `POST /plugins/<plugin_id>/settings` 配置，设置 `FORCHAT_PLUGIN_TOKEN` 时需在请求头提供 `X-ForChat-Token`。插件安装、授权与 SDK 详见[扩展机制](extensions.md)。

TriggerStore 使用 SQLite WAL 保存规则、接收时间、去重键和收件状态。内存队列只负责唤醒服务，定时事件和下一触发时间在同一个事务提交。工作流执行、工具权限、产物和回放使用现有运行时。近期事件会轮换，需要长期交付的内容应写成工作流产物。

# Pet Inbox plugin

小宠物不再内置在核心侧栏里，而是作为可安装插件存在。

## 安装

插件目录：

```text
plugins/pet/
```

在 ForChat 的插件市场使用 `Pet Inbox`，或在插件页注册该目录。

## 工具

```text
pet_inbox(limit=20, status="", kind="triggers")
pet_inbox(limit=3, kind="notes")
pet_inbox(limit=1, kind="notes", media="image")
pet_approve(event_id="evt-...")
```

收件箱默认读取或批准 `.triggers/triggers.db` 中的触发事件。启用「个人笔记」并选好文件夹后，可以在个人 Dot 问「Pet，我最近摘录了什么？」。Pet 读取最近保存的笔记，结合原文、来源和已有简评快速反馈。

在个人 Dot 明确要求查看最新保存的图片时，Pet 用图片模式读取。使用支持图片的模型并开启 `FORCHAT_VISION=1` 后，模型会收到图片内容。

## 移除

删除 `plugins/pet/` 或停用插件即可，核心 UI 不再有“小宠物”入口。

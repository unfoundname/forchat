# Git 作为 Workflow / 插件市场源

## 目标

ForChat 的 workflow 和插件不应该全部写死在主仓库。

每个 workflow / 插件可以：

```text
独立 Git 仓库
→ 通过市场安装
→ 锁定版本/commit
→ 更新/回滚
```

主仓库只保留：

- 核心 runtime；
- 插件运行时；
- workflow 包契约；
- 官方极小示例；
- 市场协议。

## 仓库拆分

```text
forchat/                  # 核心
forchat-workflows/        # 官方 workflow 集合（可再拆多个仓库）
forchat-plugins/          # 官方插件集合
社区 workflow 仓库
社区插件仓库
```

一个 workflow 仓库可以只包含：

```text
workflow.json
workflow.package.json
prompts/
checks/
acceptance.py
```

一个插件仓库包含：

```text
plugin.json
plugin.py
agent/（可选）
```

## 安装协议

未来市场安装接口：

```json
POST /workflows/install
{
  "git": "https://github.com/xxx/forchat-workflow-example",
  "ref": "v1.2.0"
}
```

插件同理：

```json
POST /plugins/install
{
  "git": "https://github.com/xxx/forchat-plugin-remote-vision",
  "ref": "v0.1.0"
}
```

安装流程：

```text
clone/fetch 到临时目录
→ 校验 workflow.package.json / plugin.json
→ 检查 entry 路径
→ 读取 checks / permissions
→ 复制到安装目录
→ 记录 source + commit
→ 启用
```

不允许：

- 自动执行仓库里的安装脚本；
- 未展示权限就自动启用；
- 覆盖未知来源的已有版本；
- 无 commit/版本记录。

## 版本记录

每个已安装包保存：

```json
{
  "source": "git",
  "url": "...",
  "ref": "v1.2.0",
  "commit": "...",
  "installed_at": "...",
  "checks": ["..."],
  "permissions": ["..."]
}
```

更新时：

```text
检查新 ref/commit
→ 校验
→ 在临时目录跑 acceptance/checks
→ 备份旧版本
→ 原子切换
→ 失败回滚
```

## 市场展示

Git 仓库只是分发源，市场仍然需要：

- 名称/描述/分类；
- 版本；
- 作者；
- 权限；
- 验收状态；
- 下载量/评分；
- 官方/社区标识。

不要把 GitHub 搜索页直接当市场。

## 与插件运行时的关系

插件仓库安装后：

```text
manifest v2
→ 进程隔离启动
→ service/agent 生命周期
→ 权限展示
```

workflow 仓库安装后：

```text
workflow package
→ registry
→ 市场可启用
→ 运行
```

## 第一版

- 支持 Git URL 安装到本地；
- 支持 tag/branch/commit；
- 记录来源；
- 手动更新；
- 不做自动执行安装脚本；
- 不做社区评分/签名（后续）。

## 后续

- 官方索引；
- 签名和校验和；
- 一键更新；
- 社区市场和审核；
- 企业私有仓库。

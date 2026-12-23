# ForChat 办公桌交互开发

当前目录是 `workbench` 分支。页面交互在这里修改、测试、提交。需要联调后端或原生窗口时，按[双目录开发说明](https://github.com/unfoundname/forchat/blob/master/docs/desktop.md#开发模式)在旁边准备 `master` 分支的 ForChat。两边分开提交，保留各自的目录结构。

## 先定位正式页面

从 `src/main.tsx` 进入 `src/forchat/HostApp.tsx`。正式页面路径为 `/ui/`，数据协议和深链见[前端接入](docs/ForChat前端接入.md)。`npm run dev` 根页面与 `src/App.tsx` 是独立演示。调整正式交互时，在宿主入口复现并检查实际结果。

| 交互 | 首先查看 |
| --- | --- |
| 项目、会话菜单、主区标签和前进后退 | `src/forchat/HostSidebar.tsx`、`src/forchat/navigation.ts`、`src/shell/WorkspacePages.tsx` |
| 项目内切换会话、需求、运行和右侧工作区 | `src/forchat/ProjectDesk.tsx` |
| 对话、附件、思考展示、输入和草稿 | `src/forchat/chat/` |
| 运行拓扑、派工、验收与交付 | `src/forchat/graph/`、`src/forchat/delivery/` |
| 终端、编辑器、Git、服务与浏览器 | `src/forchat/development/`、`src/forchat/browser/` |

## 数据与交互

保持新办公桌的页面和交互。真实模式由 ForChat 后端统一保存业务数据，前端负责展示、输入和发送操作。

- 本机浏览器存储仅限主题、密度、分栏、展开状态、阅读位置等非业务偏好。项目、会话、草稿内容、附件、任务卡、队列、运行、验收与版本都从后端读写，不在浏览器持久化。
- 暂存编辑和请求时使用内存。出现冲突时保留当前输入并核对服务端版本。重启、重连后从服务端恢复。服务失败时展示具体状态，不能填入演示数据。
- 项目共享右侧工作区，会话各自保留对话和输入。正常界面由服务端事件或自动同步更新，不放常驻刷新入口。
- 离线演示与真实模式隔离，演示数据不得迁入真实工作区。
- 项目名单击收展会话、双击进入项目。项目与会话的更多操作放行尾菜单。保留归档和恢复。主会话以自然语言判断意图。
- 沿用现有工作台视觉和共享组件。左上角保留导航，标签在主区顶部。使用系统字体，避免三角角标、常驻刷新和左上角产品标识。

## 验证交互

先运行 `npm run build:forchat`，再运行与改动对应的 `tests/host-*.spec.ts`。例如修改侧栏时执行 `npx playwright test tests/host-main.spec.ts tests/host-session-navigation.spec.ts`。这些用例使用隔离的接口数据。涉及真实读写时，在本机服务的 `/ui/` 核对操作、切换后返回及重新打开后的状态。原生窗口行为在 Electron 中核对。交接时说明测过的入口和未覆盖的部分。

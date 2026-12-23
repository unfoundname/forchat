# ForChat Desktop

Electron 负责窗口和系统对话框，Python sidecar 提供本机 API，并从 `/ui/` 加载独立办公桌项目的构建产物。前端源码、样式、组件和数据绑定由办公桌项目独立维护。

- `main.js` 管理窗口、服务与本机操作。
- `preload.js` 向办公桌主窗口提供 `window.forchat`。
- `scripts/build_sidecar.py` 在打包时将所选构建放入 `sidecar/ui`。

开发时运行 `npm run build:renderer`，默认读取 ForChat 仓库旁的 `front/workbench/dist-forchat`。也可通过 `FORCHAT_UI_ROOT` 指定可信的服务版构建目录。详见[桌面开发与打包](../../docs/desktop.md)。

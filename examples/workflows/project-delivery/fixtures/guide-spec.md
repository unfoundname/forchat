# 页面导览抽屉

在现有页面加入可键盘操作的右侧导览。内容用简短标题和三条有用提示帮助读者开始操作。原来的页面、资源和交互保留。所有新增资源在本地加载，不添加依赖。

## 文件交接

`index.html` 只增加 `guide.css` 的样式引用及一个 `defer` 的 `guide.js` 引用。`guide.js` 等 DOM 就绪后创建导览入口、遮罩及抽屉，注入 `document.body`。`guide.css` 只使用导览相关的限定选择器，不修改已有页面通用样式。

| 元素 | 类和属性 |
|---|---|
| 导览入口 | `.guide-toggle`，`data-testid="guide-toggle"`，`aria-controls="guide-drawer"`，`aria-expanded="false"` |
| 容器 | `.guide-overlay`，状态 `data-open="false"` 或 `data-open="true"` |
| 抽屉 | `.guide-drawer`，`id="guide-drawer"`，`data-testid="guide-drawer"`，`role="dialog"`，`aria-modal="true"`，`aria-labelledby="guide-title"`，用 `aria-hidden` 表示关闭状态 |
| 标题 | 标题元素 `id="guide-title"` |
| 关闭按钮 | `.guide-close`，`data-testid="guide-close"`，可见文字「关闭」或「Close」 |

导览入口请放在不会遮住已有顶栏和按钮的位置，例如右下角。按入口开抽屉，立即同步 ARIA 状态并将焦点移到关闭按钮。打开时把 Tab 与 Shift+Tab 焦点留在抽屉内。点关闭按钮或按 Escape 关抽屉并归还焦点。关闭时抽屉不可点击、不可聚焦。入口和抽屉都使用可识别的焦点样式。

抽屉紧贴视口右侧，用 `position: fixed` 和独立的层叠范围，桌面与手机均可用。关闭时抽屉本身的 `transform` 从右移至少 30 像素，并且 `opacity: 0`。打开时变为 `translateX(0)` 和 `opacity: 1`。两者退场走相反变化。闭合期间保留抽屉节点和有尺寸的 `getBoundingClientRect()`，使用 `visibility` 或 `inert` 配合可访问状态，避免 `display: none` 或 `hidden` 把动画截断。开启和关闭均使用约 360 ms 的线性或平缓过渡，让验收在 160 ms 能测到 `0.05 < opacity < 0.95`。打开的抽屉宽度不能撑开页面。`prefers-reduced-motion: reduce` 时禁用动效或把时长限制在 50 ms 内。

抽屉表面在打开、关闭和过渡期间不加边框。入口与关闭按钮保留可见的键盘焦点。

验收会在真实浏览器以桌面和手机视口打开与关闭抽屉，采样中间帧，并测试边框、键盘、焦点归还、页面溢出和外部请求。已有项目还会重跑原来的验收脚本。

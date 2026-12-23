# 外景片单的前端合约

原创纪录片片单。报头“外景片单”，专注遗址、山野与夜间观测。采用影视节目册的层级。宽屏左侧是大幅照片与片名叠字的精选轮播，右侧是窄栏“热映排行”。第二屏是整齐的照片卡片。移动端改为纵向，导航可折行。页面以纸白 #eaf0e9 为底、深松墨 #142820 为正文，轮播深色图层，铜色 #bf652e 仅用在主要操作。中文使用系统无衬线，报头和主标题可搭配宋体。保留清晰可见的键盘焦点和舒适的触控尺寸。使用照片及数据输入中的内容，禁止远程请求、外部库和内嵌站点截图。

## 约定

这里的 ID 都是工作流切片间的合约，必须准确。页面引入 theme.css，以及按目录顺序使用 defer 的 catalog.js 和 app.js。

theme.css 是已提供的视觉参考，原样保留。结构文件沿用其 CSS 接缝。报头、主区、页脚用 .site-header、.page、.site-footer；精选与排行放在 .top-fold 中，两个有界子项分别是 .stage 与 #ranking。轮播标题、文案和按钮都放在 .feature-caption 中，操作行用 .feature-actions，轮播按钮组用 .feature-nav。品牌名用 .brand-mark，副标题用 .brand-sub。列表标题和状态放在 .feed-head，换一批放在 .feed-foot。若需要仅供读屏用的标签，使用 .visually-hidden 或 .search-label。

- 顶部有 #home-link（回到初始推荐）、#search-form（内含带可访问标签的 #search-input 和提交按钮）、#show-saved（收藏）。
- 主区有 #feature、#feature-image（img）、#feature-title、#feature-open、#feature-prev、#feature-next。上一条与下一条循环切换。精选取 catalog.json 中 featured=true 的记录。
- #categories 下有四个 button[data-category]。值 all、outdoors、culture、science，文案为 全部、户外、人文、科学。切分类清空查询并回首页。当前分类通过 aria-pressed 表示。
- #ranking 包含 #ranking-list，“热映排行”的项目来自播放数降序，与当前筛选独立。
- 推荐区有 #feed-heading、#feed-status（aria-live）、#feed-list、#feed-next（换一批）。列表每页四张卡。每张卡最外层有 class="video-card" 和 data-video-id，包含图片、标题、作者和时长。标题是 button，点击打开详情。搜索、分类、翻页实时更新列表。空结果用 #feed-status 告知。初始推荐至少有两页。
- 详情使用原生 dialog#video-dialog，包含 #detail-title、img#detail-image、#detail-description、#save-video 和 #dialog-close。收藏跨刷新保存在 localStorage。点击收藏入口显示已收藏的卡片，回首页能恢复初始推荐。点击排行或精选也能打开相同详情。Esc 或关闭按钮关闭详情。
- App 入口 fetch("./catalog.json")，JSON 根为数组。每条有 id/title/creator/category/description/image/duration/views/featured。所有资源为相对当前静态页的 URL。
- catalog.js 暴露 window.createCatalog(items)，返回 {query, get, featured, top}。query({q="", category="all", page=1, size=4}={}) 返回 {items,total,pages}，按原次序进行匹配与分页。q 去除两端空格，标题和作者不区分大小写匹配。pages 允许 0。get(id) 返回匹配对象或 null。featured() 返回精选数组。top(count=4) 返回按 views 降序的片单，不改变输入数组。
- 分页提示使用“第 N / M 页”的形式，当前页 N 由界面状态管理，查询回执只提供总页数 M。翻页后同步更新提示。
- CSS 让卡片为网格，搜索、排行和弹窗易用。卡片照片比例 16:9，轮播宽屏约 2:1。桌面宽度 1440 及移动宽度 390 下均无页面水平溢出，样式不依赖网络。交互脚本渲染卡片时使用 .video-card，榜单使用可点击 button。

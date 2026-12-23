# Conduit 全栈交付

从空白工作区实现一个原创内容社区，遵循 [RealWorld](https://github.com/realworld-apps/realworld/tree/4248dbe042138a357578c15a655a38c12abba353) 的接口和页面路由。演示者能在浏览器注册、发文章、切换用户、评论、收藏和关注。服务重启后数据仍在。使用本地 SQLite、Python 标准库和原生 HTML/CSS/JS。同源运行，页面和服务均无需外部网络。实际验收范围见文末。

## 文件所有权与启动

- 数据 worker 交付 `schema.sql` 和 `seed.sql`。
- API worker 交付 `server.py` 和 `api.py`。服务用 `python server.py --host 127.0.0.1 --port 47832 --db conduit.sqlite3` 启动，`--port` 和 `--db` 也支持验收宿主传入的其他值。仅监听传入的本地地址。首次启动在一个事务中建立并填充数据库，之后重启保留数据。文件路径从 `server.py` 所在目录解析，数据库路径按 CLI 传参解析。API 与静态文件同源。只提供自己的静态文件，SPA 路由回退到 `index.html`，API 未知路由返回 JSON 404。`GET /api/tags` 可用于就绪探针。
- 前端 worker 交付 `index.html`、`style.css` 和 `app.js`，页面访问同源 `/api`。不加第三方依赖、CDN 或外链图片。避免可编辑用户内容进入 HTML 注入路径。
- 验收 worker 交付独立检查的版本回执。整合 worker 凭该回执交付 `delivery.json` 和 `RUN.md`。

## 数据库接口

列名是数据和 API worker 之间的契约。SQLite 启用外键，写操作提交事务，并正确处理 CRUD 和关联记录删除。字段的约束如下，主键 `id` 使用 SQLite 整数自增语义。

| 表 | 列与约束 |
|---|---|
| `users` | `id`, `username` 唯一大小写不敏感, `email` 唯一大小写不敏感, `password_salt`, `password_hash`, `bio` 和 `image` 可空 |
| `articles` | `id`, `author_id` 引用 users, `slug` 唯一, `title`, `description`, `body`, `created_at`, `updated_at` |
| `tags` | `id`, `name` 唯一 |
| `article_tags` | `article_id`, `tag_id` 组合主键，分别引用 articles / tags |
| `comments` | `id`, `article_id` 引用 articles, `author_id` 引用 users, `body`, `created_at`, `updated_at` |
| `favorites` | `user_id`, `article_id` 组合主键，分别引用 users / articles |
| `follows` | `follower_id`, `followed_id` 组合主键，两列均引用 users |
| `app_meta` | `key` 文本主键, `value` 文本 |

表结构和种子脚本不包含 `BEGIN`、`COMMIT`，由服务初始化事务负责。所有关联行随所属数据删除。日期存 UTC ISO 8601。密码使用随机盐和 PBKDF2-HMAC-SHA256，120000 次迭代，盐和结果用十六进制表示。API 对照 `bytes.fromhex(password_salt)` 派生密码。`app_meta` 由 API 首次运行写入随机 `jwt_secret`，便于重启后已有会话继续使用。种子脚本包含两个明确虚构的作者、恰好三篇可读的短文和对应标签，面向独立写作者社区；可为种子账户放不可登录的散列，禁止使用可预测的真实账户密码。新用户可自行注册。

## JSON API

`Authorization: Token <JWT>` 是标准调用方式，可同时支持 `Bearer`。JWT 使用 HS256，有 `sub` 和 `exp`。未登录用户可阅读全球文章、文章详情、资料、评论和标签，登录用户才能发文、评论、收藏和关注。修改或删除文章、删除评论只允许其作者。所有 SQL 参数绑定。密码字段不返回。注册、创建文章和创建评论返回 201，删除返回 204；处理 401、403、404、422，错误体形如 `{"errors":{"body":["Message"]}}`。

| 方法和路径 | 请求与返回 |
|---|---|
| `POST /api/users` | 输入 `{user:{username,email,password}}`，返回 `{user}` |
| `POST /api/users/login` | 输入 `{user:{email,password}}`，返回 `{user}` |
| `GET /api/user`, `PUT /api/user` | 获取、更新当前用户。更新输入 `{user:{username?,email?,password?,bio?,image?}}` |
| `GET /api/profiles/:username` | 返回 `{profile}` |
| `POST/DELETE /api/profiles/:username/follow` | 关注或取消，返回更新后的 `{profile}` |
| `GET /api/articles` | 全球列表，支持 `limit`（默认 20）、`offset`、`tag`、`author`、`favorited`，返回 `{articles,articlesCount}`，总数在分页前计算，按最新在前 |
| `GET /api/articles/feed` | 当前用户关注的作者列表，同样支持分页及总数 |
| `POST /api/articles` | 输入 `{article:{title,description,body,tagList:[...]}}`，服务生成唯一 slug，返回 `{article}` |
| `GET/PUT/DELETE /api/articles/:slug` | 读、改、删文章。PUT 输入 `{article:{title?,description?,body?,tagList?}}`，返回实际保存的 `{article}`。省略 `tagList` 保留原标签，`null` 无效 |
| `POST/DELETE /api/articles/:slug/favorite` | 收藏或取消，返回更新后的 `{article}` |
| `GET/POST /api/articles/:slug/comments` | GET `{comments}`。POST 输入 `{comment:{body}}`，返回 `{comment}` |
| `DELETE /api/articles/:slug/comments/:id` | 删除自己的评论 |
| `GET /api/tags` | 返回 `{tags:["..."]}` |

`user` 含 `email`, `token`, `username`, `bio`, `image`。`profile` 含 `username`, `bio`, `image`, `following`。未设置的 `bio` 和 `image` 用 JSON `null`。`article` 含 `slug`, `title`, `description`, `body`, `tagList`, `createdAt`, `updatedAt`, `favorited`, `favoritesCount`, `author`（profile），列表和动态的文章摘要省略 `body`。`comment` 含 `id`, `createdAt`, `updatedAt`, `body`, `author`（profile）。布尔值用 JSON 布尔量，计数用整数。关注和收藏幂等。

服务与 API worker 自己决定两个 Python 文件之间的内部接口。并发请求使用独立 SQLite 连接，每个连接启用外键。

## 浏览器体验

实现 `/`（全球和关注动态）、`/tag/:tag`、`/register`、`/login`、`/editor`、`/editor/:slug`、`/article/:slug`、`/profile/:username`、`/profile/:username/favorites`、`/settings`。通过链接可打开这些路径、直接重载及浏览器返回。前端页面用真实 API，JWT 存在 localStorage 的 `jwtToken`，重载时恢复会话，退出时清除。友好呈现表单错误、未登录和空状态。提供 `window.__conduit_debug__` 的 `getToken()`、`getAuthState()`、`getCurrentUser()`，给上游浏览器用例读取状态。

保留上游浏览器用例会用的 HTML 契约。注册表单输入名 `username`、`email`、`password`。文章表单输入名 `title`、`description`、`body`，其中 body 为 textarea。标签输入的占位文案为 `Enter tags`，按 Enter 添加标签。页面可见的注册、登录、发文入口分别是 `Sign up`、`Sign in`、`New Article`，提交发文按钮是 `Publish Article`。注册和登录成功前往 `/`，顶栏以 `a[href='/profile/<username>']` 展示用户名。发文后前往真实 `/article/:slug`，文章容器为 `.article-page` 且包含 h1，正文 `p` 在 `.article-content` 内，标签为 `.tag-list .tag-default`，错误为 `.error-messages`。评论框 placeholder 为 `Write a comment...`，按钮为 `Post Comment`，已发布评论显示在 `.card:not(.comment-form) .card-block`。

全球列表用 `.article-preview` 与 `.preview-link`，顶栏用 `.navbar`；`Global Feed` 与 `Your Feed` 是 `.nav-link`。保留阅读、收藏、关注及作者编辑入口。视觉用原创的出版社区风格，由文章标题和段落带出层级。确保手机与电脑都能读写、可见焦点、文本对比充足；用目录或标签帮助实际导航。除功能要求外避免装饰性计数、占位数据和营销文案。

## 独立验收

验收程序由宿主固定，用临时 SQLite 和端口启动实际服务，验证注册登录、资料、文章增删改、列表筛选分页、评论、收藏、关注动态、写入权限及重启持久性。Headless 浏览器验证桌面与手机从注册到发文章，再读回文章和会话。整合必须接收通过回执，工作区中七个实现文件的哈希必须匹配。另可对同一候选运行上游 Hurl 和 Playwright 用例，记录实际执行的范围。

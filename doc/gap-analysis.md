# 与成熟框架的差距分析与优化路线

本文档对照 Scrapy、Crawlee、scrapy-playwright、aioscpy，逐层梳理 Aiofox 的差距，并给出定位取舍与补齐顺序，作为后续迭代的工程 backlog。

> **适用基线**：`v0.1.0`，`main` @ `a367b42`（2026-12-03）。
>
> **更新（2026-12-10）**：`v1.0.x` 的工作已实现、尚未发布：按域名的响应延迟自动限速（`AutoThrottleMiddleware`）、可插拔的缓存存储（`CacheStorage` 与 Redis 存储）、MongoDB / MySQL 管道、第三方插件模板（`PLUGINS`、`aiofox newplugin` / `aiofox plugins`）、多节点分片与节点状态（`ShardedRedisScheduler`、`NodeStatus`、`aiofox nodes`）、curl_cffi 的 UA / TLS 指纹联动（`CURL_IMPERSONATE_USER_AGENT`）。文中标注「`v1.0.x`，未发版」的条目是落地后的最新状态；这一轮做过的核验记在 9.2 节。
>
> **更新（2026-12-07）**：`v0.3.x` 阶段的 HTTP 处理器连接复用与证书校验、运行指标与 Prometheus 导出、代理池、反爬检测与分流钩子、指纹配置（`CURL_IMPERSONATE`、`PLAYWRIGHT_INIT_SCRIPTS`）、ruff、GitHub Actions、Dockerfile 与 compose、新示例（登录、JSON 接口、代理池、Redis 多进程）已实现并随 `v0.3.0` 发布（2026-12-07）。标注「（v0.3.x）」的「已实现」条目是落地后的最新状态。
>
> **更新（2026-12-04）**：`v0.2.x` 阶段的续爬与优雅退出、Redis 队列确认与在途回收、`RedisDupeFilter`、内置下载器中间件与 HTTP 缓存、自动路由、Playwright 页面动作 / 截图 / 按请求 Cookie 与代理、`engine.download()` 与文件 / 图片管道、`aiofox shell` / `list`、全包类型注解 + mypy 已在 `main` 上实现并随 `v0.2.0` 发布（2026-12-04）。标注「已实现（v0.2.x）」的条目是落地后的最新状态；第 9 节进度与附录 B 已同步更新。
>
> **更新（2026-12-03）**：`v0.1.x` MVP 已在工作区实现（尚未发布）。标注「已实现（v0.1.x）」的条目是落地后的最新状态，其后的「基线 `a367b42`」保留原始核实结果；第 9 节进度与附录 B 已同步更新。
>
> **文档性质**：本文是「分析 + 待办清单」，不是已实现功能的说明。`doc/` 下其它文档只描述已落地的代码，本文正好相反——「差距与待办」栏的内容除标注「已实现（v0.1.x）」「已实现（v0.2.x）」「已实现（v0.3.x）」「`v1.0.x`，未发版」者外都还没有实现。每完成一项，请同步更新「Aiofox 现状」并勾选第 9 节的进度。
>
> 按版本编排的迭代计划见根目录 [ROADMAP.md](../ROADMAP.md)，与本文的对应关系见附录 A。

---

## 0. 阅读说明

| 栏目 / 标记 | 含义 |
|---|---|
| 成熟框架做法 | 目标参照，取自 Scrapy / Crawlee / scrapy-playwright 等已验证的设计 |
| Aiofox 现状 | 对照 `a367b42` 源码逐项核实的结果（标注「已实现（v0.1.x）」「已实现（v0.2.x）」「已实现（v0.3.x）」「`v1.0.x`，未发版」的条目为落地后的最新状态），不是推测；其中自适应并发一项经实跑确认 |
| ✅ | 已具备 |
| 🟡 | 部分具备，或名义上存在但有已知缺陷 |
| ❌ | 缺失 |
| 差距与待办 | 需要补齐的内容 |
| P1–P6 | 第 9 节的补齐优先级，P1 最高 |

源码位置写作 `路径:行号`，行号以 `a367b42` 为准。

---

## 1. 架构与调度层面

Scrapy / Crawlee / aioscpy 已经沉淀了很稳的调度底座，差距最先体现在这里。

### 1.1 队列、持久化、断点续爬

| 能力 | 成熟框架做法 | Aiofox 现状 | 差距与待办 |
|---|---|---|---|
| 队列后端 | Redis / 外部队列 | ✅ 内存队列（默认）与 Redis 队列（`redis.asyncio` 有序集合优先级队列 + 同步生产者队列）；RabbitMQ 队列模块已存在，但没有对应的调度器类 | — |
| 分布式多节点 | scrapy-redis 等分布式方案 | ✅ `RedisScheduler` 多实例共用同一队列键；worker 心跳、请求确认与在途回收（死亡 worker 的在途请求立即回队，`v0.2.x`）；显式分片（`v1.0.x`，未发版）：`ShardedRedisScheduler` 每片一个队列、一个节点负责一片，请求按稳定哈希归片（`SHARD_BY`：按域名，或按请求指纹），各节点的状态由 `NodeStatus` 扩展写进 Redis、`aiofox nodes` 查看，见[分布式分片与节点状态](./distributed.md) | 🟡 静态分片：分片数与归片规则在一轮抓取里不能变，没有运行中的再均衡，也不跨多个 Redis 实例 |
| 暂停恢复、断点续爬 | Scrapy job 持久化；Crawlee 状态持久化 | ✅ 已实现（v0.2.x）：Ctrl+C / SIGTERM 走正常关闭（在途请求放回调度器，`finish_reason = shutdown`，`SHUTDOWN_TIMEOUT`）；`JOBDIR` 单机续爬（队列 / 在途 / 指纹三部分，原子写入，`finished` 时清空，`aiofox/libs/job.py`）；Redis 队列带确认与在途回收（`REDIS_WORKER_TTL` / `REDIS_INFLIGHT_TIMEOUT`）。文档 [断点续爬与 Redis](./persistence.md)。基线 `a367b42`：❌ 无 job 持久化机制；内存队列随进程退出清空 | —（两次快照之间的请求会重抓，可调小 `JOBDIR_SAVE_INTERVAL`） |
| 去重过滤器（dupefilter） | dupefilter | ✅ 已实现（v0.1.x）：`aiofox.dupefilters.MemoryDupeFilter` + `request_fingerprint()`（HTTP 方法 + 规范化 URL + 请求体），`MemoryScheduler` / `RedisScheduler` 入队前判重，`DUPEFILTER_CLASS = None` 关闭；`RedisDupeFilter` 用 `ZADD NX` 让所有 worker 共享同一份指纹，`DUPEFILTER_TIMEOUT` 可设过期（v0.2.x）。基线 `a367b42`：❌ `Request.dont_filter` 只被透传和序列化（`aiofox/queue/convert.py:38`），调度器从不判重，重复入队的 URL 会被重复抓取 | — |

### 1.2 并发、域限速、自动限流（AutoThrottle）

| 能力 | 成熟框架做法 | Aiofox 现状 | 差距与待办 |
|---|---|---|---|
| 全局并发 | 全局并发上限 + 背压 | ✅ `CONCURRENT_REQUESTS`，用于引擎背压（`Downloader.needs_backout`） | — |
| 按域名 / IP 独立并发 | 每域名一个 slot，各自限并发，避免封 IP | ✅ 已实现（v0.1.x）：下载器按主机名（或 `meta["download_slot"]`）为每个请求划分 Slot，各自限并发与延迟；浏览器请求走独立的 `playwright:<host>` Slot（`aiofox/core/downloader/__init__.py`）。基线 `a367b42`：🟡 `CONCURRENT_REQUESTS_PER_DOMAIN` / `_PER_IP` 配置项存在，但下载器只创建**一个全局 `Slot`**（`aiofox/core/downloader/__init__.py:78-79`），`DOWNLOAD_SLOT` 常量定义后从未使用——实际效果是所有域名共用一个并发上限 | —（按 IP 划分需自行用 `download_slot` 指定分组键） |
| 请求延迟 | 按域名独立延迟，带随机抖动 | ✅ 已实现（v0.1.x）：`DOWNLOAD_DELAY` / `RANDOMIZE_DOWNLOAD_DELAY` 下沉到各 Slot，按域名独立计时。基线 `a367b42`：🟡 `DOWNLOAD_DELAY` + `RANDOMIZE_DOWNLOAD_DELAY` 生效，但延迟加在全局出队循环里（`aiofox/core/downloader/__init__.py:97-98`），是全局节拍而非按域名 | — |
| 自动限流 | AutoThrottle：根据响应速度自动降速，避免封 IP | ✅ 已实现（v0.1.x）：改为 `Downloader.set_total_concurrency()` 直接作用于运行中的下载器（全局与各 Slot 一起缩放），不再写 `Settings`；默认仍关闭。基线 `a367b42`：🟡 `AdaptiveConcurrencyMiddleware` 存在但默认关闭，且**开启后启动即失败**：初始化调用 `settings.set('CONCURRENT_REQUESTS', …)`（`aiofox/middleware/adaptive_concurrency.py:36`），而 `Crawler.__init__` 已执行 `settings.freeze()`（`aiofox/crawler.py:34`），实测抛出 `TypeError: Trying to modify an immutable Settings object`。即使写入成功，`Downloader` 也只在启动时读取一次并发值，运行期修改设置不会生效 | —（按域名的延迟调节见下一行） |
| AutoThrottle 式延迟调节 | 按域名的响应延迟调整请求间隔，被拒绝时放慢 | ✅ 已实现（`v1.0.x`，未发版）：下载器中间件 `AutoThrottleMiddleware`（权重 805，`AUTOTHROTTLE_ENABLED`）给每个下载槽位记最近 `AUTOTHROTTLE_WINDOW_SIZE` 次响应的延迟，间隔定为 `max(平均延迟, 目标延迟) / 目标并发`；429 / 5xx、传输出错、被判为封禁时间隔立刻乘以 `AUTOTHROTTLE_PENALTY`，之后每个健康的窗口回落 10%。见 `doc/middlewares.md` 第 10 节 | — |

### 1.3 混合模式调度（最核心的差异化点）

Aiofox 的卖点是 HTTP 快请求 + Playwright 浏览器混合。成熟方案里很多是「全部走浏览器」或者「插件外挂浏览器」，没有原生统一调度。要做出差异化，需要一套统一规则：什么时候用纯 HTTP、什么时候自动切浏览器、浏览器实例池如何复用、实例如何回收、如何避免频繁启停浏览器（浏览器是巨大的资源开销）。风险点也很明确：如果没有池化，大量任务反复启动 Playwright，内存暴涨、稳定性变差。

| 能力 | Aiofox 现状 | 差距与待办 |
|---|---|---|
| 下载器分发层 | ✅ 已实现（v0.1.x）：`Downloader` 按 `meta["playwright"]` 把请求路由到 `PlaywrightDownloadHandler`，其余走 `DOWNLOAD_HANDLER`；浏览器处理器按需懒加载。基线 `a367b42`：❌ 下载器只实例化**单个** `DOWNLOAD_HANDLER`（`aiofox/core/downloader/__init__.py:61`），没有按请求路由到不同 handler 的层 | — |
| 浏览器池 | ✅ 已实现（v0.1.x）：`BrowserPool`（`aiofox/core/downloader/browser_pool.py`）在整个抓取期间复用一个浏览器实例，匿名上下文按使用次数 / 空闲时间回收，`session_id` 使用专属上下文。基线 `a367b42`：❌ 包内没有任何 Playwright 代码，`pyproject.toml` 仅预留了 `playwright` extra | — |
| 槽位隔离 | ✅ 已实现（v0.1.x）：浏览器请求使用独立的 `playwright:<host>` Slot，另受全局 `PLAYWRIGHT_MAX_PAGES` 页面数上限约束。基线 `a367b42`：❌ 只有一个全局 Slot，将来的浏览器请求会与 HTTP 请求争抢同一并发额度 | — |
| 自动路由规则 | ✅ 已实现（v0.2.x）：`HybridRoutingMiddleware`（`AUTO_BROWSER_ENABLED`）按 URL 正则 / 状态码 / 缺失选择器 / 爬虫 `needs_browser` 钩子把需要 JavaScript 的页面自动改走浏览器，只路由一次，`meta["auto_routed"]` 记录命中规则（`aiofox/libs/downloadermiddlewares/hybridrouting.py`，文档 [内置中间件与缓存](./middlewares.md)） | — |

---

## 2. 浏览器 & Playwright

Crawlee 原生就做了浏览器上下文池、指纹、代理健康检查、页面自动等待；Playwright 本身有 auto-wait，但框架层要封装好。Aiofox 在 `v0.1.x` 落地了最小可用集（上下文池、会话隔离、资源拦截、等待策略、崩溃恢复），`v0.2.x` 又补上交互封装、截图、按请求 Cookie / 代理与上下文指纹设置；WebGL / Canvas 指纹与代理健康检测仍是空白。

| 差距点 | 成熟参照 | Aiofox 现状 |
|---|---|---|
| 浏览器上下文隔离、Cookie / Session 隔离 | Crawlee 上下文池 | 🟡 部分实现（v0.1.x 浏览器侧，v0.2.x 补 HTTP 侧 Cookie）：浏览器侧 `meta["session_id"]` 绑定独立 `BrowserContext`（Cookie / 存储隔离，页面失败不丢会话），匿名请求复用上下文池；HTTP 侧 `CookiesMiddleware`（`COOKIES_ENABLED`）记住并回传 `Set-Cookie`，`meta["cookiejar"]` 可分罐。基线 `a367b42`：❌ 无浏览器代码；HTTP 侧同样没有会话隔离（httpx 后端每个请求新建 `AsyncClient`，响应的 `Set-Cookie` 不会自动带入后续请求） |
| 指纹管理：User-Agent、viewport、WebGL、Canvas 指纹，stealth 集成 | Crawlee fingerprint | 🟡 部分实现（v0.2.x）：上下文指纹设置 `PLAYWRIGHT_USER_AGENT` / `PLAYWRIGHT_VIEWPORT` / `PLAYWRIGHT_LOCALE` / `PLAYWRIGHT_TIMEZONE_ID` / `PLAYWRIGHT_EXTRA_CONTEXT_ARGS`（任意 `new_context()` 参数）；v0.3.x 新增 `PLAYWRIGHT_INIT_SCRIPTS`（每个上下文先于页面脚本运行的 JS）。WebGL / Canvas 指纹与 stealth 集成仍无（脚本要自己写），见[代理池与反爬检测](./anti-block.md) |
| 代理健康检测：失效代理自动剔除、代理轮换策略 | Crawlee（这块做得很成熟） | ✅ 已实现（v0.3.x）：代理池 `ProxyPoolMiddleware`（`PROXY_POOL_ENABLED`，权重 760）——列表 / 文件 / 接口三种来源与定时刷新，`round_robin` / `random` / `fastest` 三种策略，连接失败立即换代理（`PROXY_RETRY_TIMES`），连续失败暂停（`PROXY_MAX_FAILURES` / `PROXY_BAN_TIME`），`PROXY_HEALTHCHECK_URL` 定期检查并永久剔除失效代理，池子耗尽时按 `PROXY_ON_EXHAUSTED` 失败或直连。http / socks5 / socks5h 代理在 httpx、aiohttp、requests、curl_cffi 四个处理器上都经本地代理实测。文档 [代理池](./anti-block.md#1-代理池)。基线 `a367b42`：❌ 无 | — |
| 交互封装：点击、滚动、表单、等待选择器、拦截不必要资源（图片、字体，节省带宽） | Playwright auto-wait | ✅ 已实现（v0.2.x）：声明式页面动作 `meta["playwright_page_action"]`（click / fill / press / scroll / wait_for / wait，`aiofox/core/downloader/playwright_actions.py`）与接收页面的可调用动作；截图 `meta["playwright_screenshot"]`（响应 meta 或落盘 `playwright_screenshot_path`）；等待选择器（`playwright_wait_for`）、导航停止条件（`playwright_wait_until`）与默认拦截 `image` / `media` / `font`（`PLAYWRIGHT_BLOCK_RESOURCES`）为 v0.1.x 已有。文档 [Playwright 浏览器渲染](./playwright.md)。基线 `a367b42`：❌ 无 |
| 异常兜底：页面崩溃、浏览器进程卡死、超时、页面无响应时自动重启实例 | Crawlee | ✅ 已实现（v0.1.x）：浏览器断开即自动重启并重试当前请求（`PLAYWRIGHT_MAX_RESTARTS`）；页面超时 / `net::ERR_*` 映射为 `TimeoutError` / `ConnectionError` 交给内置重试；失败的页面其匿名上下文被回收。基线 `a367b42`：❌ 无 |

与 scrapy-playwright 的区别：它是插件模式，而 Aiofox 要做原生混合。这是优势，但也意味着这套生命周期要自己维护，坑更多。

---

## 3. 数据链路、Item、Pipeline、导出

Scrapy 的 Item / ItemLoader、校验、清洗、多条 Pipeline 链（入库、去重、图片下载、导出）、内置 Feed Exporter（json / csv / xml）是多年沉淀；Crawlee 也有数据集存储。

| 能力 | Aiofox 现状 | 差距与待办 |
|---|---|---|
| 声明式数据模型 | ✅ 已实现（v0.1.x）：`aiofox.item.Item` / `Field`（类型、默认值、必填），`ItemPipelineManager` 执行前自动校验并抛出 `ItemValidationError`；裸 `dict` 仍兼容。基线 `a367b42`：❌ Item 就是普通 `dict`，仅有 `DropItem` 异常供 Pipeline 丢弃数据 | — |
| 结构化数据校验、字段清洗 | 🟡 部分实现（v0.1.x）：字段校验已内置（`Item.validate()`，失败触发 `item_error`）；字段清洗 / ItemLoader 未实现。基线 `a367b42`：❌ 无 | 清洗（ItemLoader 式的输入 / 输出处理） |
| Pipeline 链 | ✅ `ITEM_PIPELINES` 按优先级组成链，支持 `process_item` 及 `open_spider` / `close_spider` 钩子（`aiofox/middleware/itempipeline.py`、`aiofox/middleware/manager.py`） | — |
| 内置导出（Feed Exporter） | ✅ 已实现（v0.1.x）：`FeedExporter` + JSON Lines / CSV 导出器（`aiofox/libs/extensions/feedexport.py`、`aiofox/exporters.py`），CLI `-o` / `-O` / `-t` 与 `FEEDS` 生效。基线 `a367b42`：❌ CLI 的 `-o` / `-O` / `-t` 选项已声明（`aiofox/commands/__init__.py:110-115`）但从未被读取，传入后**静默无效**；文档只给了自定义 JSONL Pipeline 示例（`doc/examples.md` §4） | XML 等更多格式 |
| 文件 / 图片批量下载 | ✅ 已实现（v0.2.x）：`FilesPipeline` / `ImagesPipeline`（`aiofox/libs/pipelines/`）下载 Item 列出的 URL，按内容 SHA-1 哈希存储（同内容只存一份，再次出现记 `uptodate`），图片管道按魔数校验并支持缩略图与尺寸过滤（Pillow），并发由 `CONCURRENT_MEDIA_REQUESTS` 控制，下载经 `engine.download()` 走全部下载器中间件。文档 [文件与图片管道](./pipelines.md)。基线 `a367b42`：❌ 无 | — |
| 多后端输出 | ✅ 数据库已实现（`v1.0.x`，未发版）：`MongoPipeline` / `MySQLPipeline`（`aiofox/libs/pipelines/mongo.py`、`mysql.py`，可选依赖 `aiofox[mongodb]` / `aiofox[mysql]`）攒批写入、发不出去的批次保留重试、按唯一键去重，见[数据库管道](./databases.md)；本地文件与标准输出（v0.1.x）已内置；S3、消息队列仍需自写（在 `BufferedPipeline` 上给一个存储即可）。基线 `a367b42`：❌ 无内置，需自写 Pipeline | S3、消息队列 |

---

## 4. 中间件、扩展生态

成熟框架的中间件体系是护城河。如果中间件体系单薄，后续用户写自定义逻辑会很痛苦。

| 能力 | Aiofox 现状 | 差距与待办 |
|---|---|---|
| 扩展机制（不改源码接入自定义逻辑） | ✅ `MiddlewareManager` + `DOWNLOADER_MIDDLEWARES` / `ITEM_PIPELINES` / `EXTENSIONS`；Spider 上也可直接定义 `process_request` / `process_response` / `process_exception` 钩子（`aiofox/core/downloader/__init__.py:104-120`）。插件（`v1.0.x`，未发版）：中间件、管道、扩展和设置可以做成独立的包，项目在 `PLUGINS` 里点名才生效，插件写的配置都在 `addon` 优先级（项目始终说了算），`aiofox newplugin` 从模板生成插件包、`aiofox plugins` 列出已安装的插件，见[插件](./plugins.md) | — |
| 内置下载中间件 | ✅ 已实现（v0.2.x）：12 个全部登记在 `DOWNLOADER_MIDDLEWARES_BASE`（`aiofox/settings/default_settings.py`）——默认开启 `AdaptiveConcurrencyMiddleware` / `RetryMiddleware` / `DownloaderStats`，其余按设置启用：`HttpError` / `UserAgent` / `DefaultHeaders` / `Redirect` / `Cookies` / `HttpCache` / `HybridRouting` / `VerboseLogging` / `Snapshot`。文档 [内置中间件与缓存](./middlewares.md)。基线 `a367b42`：🟡 只有 `AdaptiveConcurrencyMiddleware` 和 `DownloaderStats` 两个（`aiofox/settings/default_settings.py:105-110`） | — |
| Header、Cookie、UA、缓存中间件 | ✅ 已实现（v0.2.x）：`DefaultHeadersMiddleware`（只补缺失的头，列表值按域轮换）、`UserAgentMiddleware`（str / 列表 / callable）、`CookiesMiddleware`（`meta["cookiejar"]`、`dont_merge_cookies`、`COOKIES_DEBUG`）、`HttpCacheMiddleware`（自定义 Policy / Storage，浏览器渲染结果也缓存；存储后端可插拔——`v1.0.x`，未发版：基类 `CacheStorage`，内置磁盘与 Redis 两种，见[内置中间件与缓存 §7](./middlewares.md#7-http-缓存)）。文档 [内置中间件与缓存](./middlewares.md)。基线 `a367b42`：❌ 均无；UA 随机化需借助 `anti-header` / `anti-useragent` 在 `process_request` 里手写 | — |
| 代理 | 🟢 `meta["proxy"]` 指定单个代理（5 个 HTTP 后端均支持）；浏览器请求另有 `meta["playwright_proxy"]`（v0.2.x，绑定到该次请求的上下文）；代理池（v0.3.x，`PROXY_POOL_ENABLED`）自动分配、失败即换、健康检查，见[代理池](./anti-block.md) | — |
| 重定向 | ✅ 已实现（v0.2.x）：`RedirectMiddleware` 在引擎里跟随（`REDIRECT_ENABLED` 开启后由中间件接管；默认跟随 `301 / 302 / 303 / 307 / 308`，上限 `REDIRECT_MAX_TIMES`，跨主机去掉凭证，`meta["dont_redirect"]` 按请求关闭）。文档 [内置中间件与缓存](./middlewares.md)。基线 `a367b42`：🟡 交给 HTTP 客户端库处理，没有 Redirect 中间件；httpx 后端写死 `follow_redirects=True` | — |
| 重试 | ✅ 已实现（v0.1.x）：`aiofox.libs.downloadermiddlewares.retry.RetryMiddleware`，对超时 / 连接类异常与 `RETRY_HTTP_CODES` 自动重试。基线 `a367b42`：❌ 包内没有任何重试逻辑：下载失败后除非中间件 / Spider 钩子把请求转回队列，否则该请求只会留下错误日志，不会重试 | — |
| 重试策略 | ✅ 已实现（v0.1.x）：区分可重试（超时、连接错误、`RETRY_HTTP_CODES`）与不可重试（404 等），指数退避 + 上限 + 最大次数，遵循 `Retry-After`。基线 `a367b42`：🟡 `doc/examples.md` §3 给出了自定义示例（状态码集合 + 超时 / 连接异常 + 最大次数 + 指数退避），但未内置，也未处理 `Retry-After` | — |

---

## 5. 反爬、指纹、稳定性

这是现在爬虫框架最容易拉开差距的地方。

| 能力 | Aiofox 现状 | 差距与待办 |
|---|---|---|
| 基础：UA 池、Header 随机化 | 🟡 部分实现（v0.2.x）：`USER_AGENT` / `DEFAULT_HEADERS` 支持 str / 列表（按下载槽固定轮换）/ callable；`anti-header`、`anti-useragent` 深度随机化仍要在 `process_request` 里手写 | 深度 UA / Header 随机化 |
| 进阶：TLS 指纹 / JA3 | ✅ `TLS_CIPHERS = True`（全局或单请求 `meta`）时，`curl_cffi` 后端随机模拟浏览器 TLS 指纹（chrome99 … safari15_5，`aiofox/core/downloader/handlers/curl_cffi.py`）；aiohttp / httpx / requests 后端只做随机 cipher 套件。v0.3.x 起可以用 `CURL_IMPERSONATE` 或单请求 `meta["impersonate"]` 指定模仿的浏览器。UA 与 TLS 指纹联动（`v1.0.x`，未发版）：模仿浏览器的请求带该浏览器自己的 `User-Agent` 和 `sec-ch-ua*`，请求自带的这几个请求头不发（`CURL_IMPERSONATE_USER_AGENT`，默认开启），见[代理池与反爬检测 §3.1](./anti-block.md#31-ua-与-tls-指纹联动) | — |
| 浏览器指纹 | 🟡 部分实现（v0.2.x，见第 2 节）：上下文级 UA / viewport / locale / 时区可配；v0.3.x 新增初始化脚本 `PLAYWRIGHT_INIT_SCRIPTS` | WebGL / Canvas 指纹、stealth 集成 |
| Cloudflare / 人机验证识别 | ✅ 检测与分流已实现（v0.3.x）：`BanDetectionMiddleware`（`BAN_DETECTION_ENABLED`，权重 810）按状态码（`BAN_STATUS_CODES`）、正文正则（`BAN_PATTERNS`）、CSS 选择器（`BAN_SELECTORS`）与爬虫钩子 `is_banned` 判断，响应带 `ban_reason` 与 `banned` 标志；`BAN_ACTION` 为 `retry` / `proxy` / `browser` 时换一种方式重新请求，钩子 `handle_ban` 可自定义。不内置验证码破解。文档 [代理池与反爬检测](./anti-block.md)。基线 `a367b42`：❌ 无 | 验证码破解（不做） |
| 错误分类：封禁、验证码、网络波动、页面结构变更 | 🟡 封禁 / 验证码页面由反爬检测标记（`response.ban_reason`，v0.3.x）；网络波动为 `TimeoutError` / `ConnectionError`（内置重试）；页面结构变更没有分类 | 页面结构变更分类 |
| 监控指标：成功率、失败率、每个域名耗时、代理错误统计 | 🟢 按爬虫和域名的指标已实现（v0.3.x）：`MetricsMiddleware`（权重 845）记录尝试、响应（按状态码）、失败（按异常）、耗时直方图与 Item 去向，下载器的在途 / 排队 / 传输中 / 并发上限为 gauge；`crawler.metrics` 可读、可加自定义指标；`PrometheusExporter`（`PROMETHEUS_ENABLED`）提供 `/metrics` 端点。`LogStats` + 内存 Stats 另有总数与按域名的汇总。文档 [运行指标与 Prometheus](./metrics.md)。代理错误统计随代理池（见上）。基线 `a367b42`：🟡 只有总数，没有按域名的统计 | — |
| 会话保持 | 🟡 部分实现（v0.3.x）：浏览器侧 `session_id` 独立上下文已实现；HTTP 侧默认复用连接（`DOWNLOAD_KEEP_ALIVE`，Cookie 不跨请求保留，`CookiesMiddleware` 负责跨请求携带，v0.3.x 起重定向途中设置的 Cookie 也记得住），但没有会话池，也不支持代理 / 指纹与会话的绑定。基线 `a367b42`：❌ 无会话池；httpx 后端每请求新建客户端（无连接复用），aiohttp 后端开启 `REQUESTS_SESSION_STATS` 后全局共享一个会话 | HTTP 会话隔离池：独立 Cookie、指纹、代理绑定；浏览器会话持久化（`storage_state`） |

---

## 6. 文档、CLI、调试、可观测性

开源项目最容易被忽略的部分：很多技术原型功能能跑，但没法推广。

| 能力 | Aiofox 现状 | 差距与待办 |
|---|---|---|
| CLI 基础命令 | ✅ `startproject`、`genspider`、`onespider`、`crawl`、`runspider`、`version`；`v0.1.x` 新增 `new`、`run`；`v0.2.x` 新增 `shell`、`list`；`v1.0.x` 新增 `newplugin`、`plugins`、`nodes`（未发版） | — |
| 交互调试 | 🟡 部分实现（v0.2.x）：`aiofox shell`（`fetch` / `view` / `await_`、`--snapshot` / `-c` / 标准输入 / `--spider`，下载走真实引擎与中间件）与 `aiofox list` 已实现（`aiofox/commands/shell.py`、`aiofox/commands/list.py`，文档 [调试工具](./debugging.md)）；`parse`、`fetch`、`bench` 命令仍无 | `parse`、`fetch`、`bench` |
| 完整文档 | ✅ `doc/` 下 24 篇（快速开始、架构、配置参考、组件、示例、FAQ、API、迁移、测试贡献、中英文索引、Playwright、续爬与 Redis、内置中间件与缓存、文件与图片管道、调试工具、差距分析、运行指标与 Prometheus、代理池与反爬检测、Web UI、本地抓包配合图片管道、数据库管道、插件、分布式分片与节点状态）+ `CHANGELOG.md` + 根目录的英文贡献指南 `CONTRIBUTING.md`；`v0.2.x` 新增 `doc/persistence.md`、`doc/middlewares.md`、`doc/pipelines.md`、`doc/debugging.md`，`v0.3.x` 新增 `doc/metrics.md`、`doc/anti-block.md`，Web UI 阶段新增 `doc/webui.md`，`v1.0.x` 新增 `doc/databases.md`、`doc/plugins.md`、`doc/distributed.md` | — |
| 示例 | ✅ `doc/examples.md` 17 个场景（`v0.2.x` 新增自动路由、HTTP 缓存、文件 / 图片管道、断点续爬四节，`v0.3.x` 新增登录、JSON 接口、Redis 多进程三节，代理一节改为内置代理池，`v1.0.x` 新增分片一节）+ `example/` 十个示例：`v0.1.x` 的 `hybrid_quotes.py`（静态 HTTP + JS 渲染混合），`v0.2.x` 的 `auto_routing_quotes.py`（自动路由 + 截图），`v0.3.x` 的 `login_quotes.py`（CSRF 登录）、`ajax_quotes.py`（JSON 接口翻页）、`proxy_pool_quotes.py`（代理池 + 反爬检测）与 `redis_workers/`（多进程共享 Redis 队列 + 外部投递），以及 `boss_zhipin.py`（BOSS 直聘：浏览器会话、截取接口 JSON 的页面动作、反爬检测）与 `v1.0.x` 的 `redis_shards/`（分片抓取：每片一个队列、一个节点负责）。基线 `a367b42`：🟡 三个示例，缺登录态、代理池、分布式场景 | — |
| 日志分级 | ✅ loguru 分级、级别图标、文件轮转（`LOG_FILE`） | — |
| 请求 / 响应快照、错误栈 | ✅ 已实现（v0.2.x）：`SnapshotMiddleware`（`SNAPSHOT_DIR`，每个响应连同请求存一个 pickle，`meta["dont_snapshot"]` 排除），`aiofox shell --snapshot` 离线回放，`load_snapshot()` 可在代码里打开。文档 [调试工具](./debugging.md)。基线 `a367b42`：🟡 异常有 traceback 日志；没有请求 / 响应快照 | — |
| 监控 | 🟢 Prometheus 指标已实现（v0.3.x，`PROMETHEUS_ENABLED`，文本格式自带渲染、无运行时依赖）；`LogStats` 周期日志带失败数与已用时间；Web UI 已实现（`aiofox web`：在浏览器里启动、观察、停止爬虫，带实时日志、item 与进度，别处启动的抓取设置 `WEB_REPORT_DIR` 后同样出现在里面，见 [Web UI](./webui.md)） | — |
| 测试与 CI | ✅ 45 个测试模块共 913 个用例（`python -W default -m tests.run_tests`，含本地 HTTP 服务端到端、真实浏览器（抓取与 Web UI 的冒烟测试）、fakeredis 上的 Redis、连接复用 / 代理池 / 反爬检测与类型注解 / mypy 测试；依赖缺失时相应用例自动跳过）；GitHub Actions（`.github/workflows/ci.yml`）：`lint`（`ruff check` + `compileall` + `mypy`）、`test`（Ubuntu 上 Python 3.12 / 3.13 各跑一遍全量，装好 chromium）、`build`（`python -m build` + `twine check` + 确认 wheel 带着全部界面文件和模板文件）、`web`（重新构建界面并与提交的文件逐字节比对），失败的用例在运行页面上有注解与汇总，失败时保留测试日志 | — |

---

## 7. 生态、发布、维护

| 事项 | Aiofox 现状 | 差距与待办 |
|---|---|---|
| 标准打包 | ✅ PEP 621 `pyproject.toml`，`requires-python >= 3.12` | — |
| 版本号、changelog、semver | ✅ `aiofox/VERSION` + `CHANGELOG.md`（Keep a Changelog + Semantic Versioning） | 持续维护 |
| 类型注解 | ✅ 已实现（v0.2.x）：全包类型注解并随包发布 `py.typed`，`pyproject.toml` 配置 `[tool.mypy]`（仓库根目录 `python -m mypy`，0 错误），`tests/test_type_annotations.py` 守住注解完整。基线 `a367b42`：🟡 约 7% 的函数带返回类型注解（522 个中 38 个） | — |
| 社区流程 | ✅ issue 模板与 PR 模板（`v0.3.x`，`.github/ISSUE_TEMPLATE`、`.github/pull_request_template.md`）与英文贡献指南 `CONTRIBUTING.md`（`v1.0.x`；中文的约定在 `doc/testing-and-contributing.md` 第 5 节） | — |
| 兼容性 | ✅ 声明 Python 3.12 / 3.13，Windows / macOS / Linux；`Dockerfile` 已有（`v0.3.x`：`python:3.12-slim` 上的 `http` 与带 Playwright + Chromium 的 `browser` 两个 target）与 `deploy/docker-compose.yml`（Redis + 共享队列的 worker）、`deploy/docker-compose.shards.yml`（Redis + 三个分片节点） | — |
| 依赖锁定 | 🟡 `playwright` extra 未锁版本；浏览器内核需手动执行 `playwright install chromium`，没有自动安装流程 | None |
| 工具链配置 | ✅ `[tool.mypy]`（v0.2.x）与 `[tool.ruff]`（v0.3.x，最小规则集 `E9` + `F`）已配置；测试用标准库 `unittest`（`python -m tests.run_tests`） | — |

---

## 8. 定位取舍建议

不要直接对标 Scrapy 的全量生态，那是十几年的积累。Aiofox 最好聚焦：

> **原生混合调度：优先轻量 HTTP，遇到 JS 渲染 / 交互需求自动路由到 Playwright 浏览器池，一套 spider 写法，两种执行模式。**

---

## 9. 优先补齐顺序

| 优先级 | 主题 | 关键事项 | 对应章节 | 现状要点 |
|---|---|---|---|---|
| P1 | 浏览器池 + 混合调度策略（最核心差异化） | 下载器分发层（按 `meta["playwright"]` 路由）；浏览器上下文池、实例回收；HTTP 槽与浏览器槽分离；自动路由规则；崩溃 / 卡死自动重启 | 1.3、2 | 已完成：按 `meta["playwright"]` 路由、浏览器上下文池、独立浏览器 Slot、崩溃自动重启（`v0.1.x`）；自动路由规则已随 `v0.2.x` 补齐（`HybridRoutingMiddleware`） |
| P2 | 持久队列 + 断点续爬、基础去重 | request fingerprint + seen 集合（内存 / Redis）；job 持久化、暂停恢复 | 1.1 | 已完成（`v0.2.x`）：优雅退出、`JOBDIR` 续爬、Redis 队列确认与在途回收、`RedisDupeFilter`（`MemoryDupeFilter` 为 `v0.1.x`）；多节点分片与节点状态已完成（`v1.0.x`，未发版） |
| P3 | 标准中间件、重试、限速 | 内置 RetryMiddleware（错误分类、最大次数、指数退避、`Retry-After`）；DefaultHeaders / UA / Cookies / Redirect 中间件；按域名 slot；修复自适应并发 | 1.2、4 | 已完成（`v0.2.x`）：DefaultHeaders / UA / Cookies / Redirect / HttpCache 中间件（重试、按域名 Slot、自适应并发修复为 `v0.1.x`） |
| P4 | Item 与 Pipeline 导出 | Item / 校验；Feed Exporter（打通已声明的 `-o` / `-O` / `-t`）；文件 / 图片 Pipeline | 3 | `Item` / 校验、Feed Exporter 已完成（`-o` / `-O` / `-t` 已打通）；文件 / 图片 Pipeline 已完成（`v0.2.x`）；MongoDB / MySQL 管道已完成（`v1.0.x`，未发版） |
| P5 | 文档、示例、CLI、调试 shell | `aiofox shell` / `list`；分场景示例；CI；issue / PR 模板 | 6、7 | 已完成：`aiofox new` / `run`、`doc/playwright.md` 与混合示例（`v0.1.x`），`shell` / `list`、调试与专题文档、自动路由示例（`v0.2.x`），CI、issue / PR 模板、登录 / JSON 接口 / 代理池 / Redis 多进程示例（`v0.3.x`） |
| P6 | 代理健康、指纹、监控指标 | 代理池 + 健康检测 + 轮换策略；UA / TLS 指纹联动；Prometheus 指标 | 5 | 已完成：代理池 + 健康检测、Prometheus 指标、反爬检测标记与分流、`CURL_IMPERSONATE` 与初始化脚本（`v0.3.x`）；UA / TLS 指纹联动（`v1.0.x`，未发版） |

### 9.1 进度跟踪

- [x] **P1** 浏览器池 + 混合调度策略 — 已完成（`v0.1.x`；自动路由规则随 `v0.2.x` 补齐）
- [x] **P2** 持久队列 + 断点续爬、基础去重 — 已完成（优雅退出、`JOBDIR` 续爬、Redis 队列确认与在途回收、`RedisDupeFilter`，`v0.2.x`；多节点分片与节点状态为 `v1.0.x`，未发版）
- [x] **P3** 标准中间件、重试、限速 — 已完成（重试、按域名 Slot、自适应并发修复为 `v0.1.x`；DefaultHeaders / UA / Cookies / Redirect / HttpCache 为 `v0.2.x`）
- [x] **P4** Item 与 Pipeline 导出 — 已完成（Item / 校验 / Feed Exporter 为 `v0.1.x`；文件 / 图片 Pipeline 为 `v0.2.x`）
- [x] **P5** 文档、示例、CLI、调试 shell — 已完成（`shell` / `list`、调试与专题文档、自动路由示例为 `v0.2.x`；CI、issue / PR 模板、登录 / JSON 接口 / 代理池 / Redis 多进程示例为 `v0.3.x`）
- [x] **P6** 代理健康、指纹、监控指标 — 代理池（含健康检测）、运行指标与 Prometheus 导出、反爬检测标记与分流、`CURL_IMPERSONATE` / `PLAYWRIGHT_INIT_SCRIPTS` 已完成（`v0.3.x`）；UA / TLS 指纹联动已完成（`v1.0.x`，未发版）

### 9.2 `v1.0.x` 这一轮的核验记录

截至 2026-12-10。`v1.0.x` 的五项功能（AutoThrottle、可插拔的缓存存储、MongoDB / MySQL 管道、插件、分片与节点状态）、UA / TLS 指纹联动和英文贡献指南都已实现，尚未发布。本地能做的核验都做了：Windows 和三个 Linux 容器（带浏览器的镜像、`python:3.12-slim`、`python:3.13-slim`）上全套 913 个用例各通过一遍；Linux 上的 mypy、ruff 和字节码编译检查没有报告；从 LF 克隆构建的 wheel 和源码包通过 `twine check`，wheel 带着全部界面文件和模板文件；装进全新环境后界面、登录、从页面发起的抓取、别处启动的抓取、从命令行启动并导出 JSON Lines 的抓取和 `aiofox newplugin` / `plugins` / `nodes` 都正常；MongoDB / MySQL 管道对着一次性的容器真写真读通过；Redis 上的两组用例、分片示例与 compose 文件对着一次性的 Redis 各跑过一遍（见下面）；`Dockerfile` 的 `http` 和 `browser` 两个 target 都重建过并确认能启动。持续集成（GitHub Actions）在推送之后运行，结果看仓库的 Actions 页。

这一轮留下的核验事项都做完了。已经处理、不再列入待办的几件：

- **Docker 镜像的 `browser` target**（2026-12-10）：`docker build` 的默认 target（HTTP 处理器 + Playwright + Chromium；构建参数与机器上原有的镜像相同：`PLAYWRIGHT_VERSION=1.57`，`PLAYWRIGHT_DOWNLOAD_HOST` 指向 npmmirror）从 `f9e7b85` 的 LF 克隆重建成功——第一次构建时 Debian 的源对个别包返回 502，重试一次后通过。在镜像里确认能启动：`aiofox version` 正常；用镜像里装好的包（不另装任何东西）跑一次抓取，一页走 HTTP、一页经 Playwright 渲染，两页都抓到；测试集里依赖真实浏览器的 6 个用例在这个镜像里通过。
- **对真实 Redis 的用例、分片示例与 compose 文件**（2026-12-10，对着只绑定 `127.0.0.1` 的一次性 Redis）：`tests/test_integration_services.py` 的 `TestTheCacheOnAServer` 与 `TestACrawlInShardsOnAServer` 通过；`example/redis_shards/` 的三个节点（同时启动、相隔几秒启动各一遍）把 quotes 站点抓完，`aiofox nodes` 在运行中和结束后都看得到它们；`deploy/docker-compose.shards.yml` 从构建到 `down` 走了一遍，三个节点各自结束。
- **晚启动的 worker 把起始页再抓一遍**：上一件找出来的问题。起始请求带着 `dont_filter`，去重过滤器不管它们，每个晚启动的 worker 都把自己的一份再推进队列——60 页的站点抓成 61 页、150 条 Item 抓成 160 条，`RedisScheduler` 的几个 worker 和分片的几个节点都是这样，而文档里写的是「去重过滤器只放第一个节点的那份通过」。已修：Redis 里记下这一轮已入队的起始请求（`<QUEUE_KEY>:starts`），第一个取到它的 worker 入队，其余的跳过；修后同样的一遍是 60 页 / 150 条。说明见[断点续爬与 Redis](./persistence.md)第 3 节，测试是 `tests/test_redis_scheduler.py` 的 `TestTheStartRequestsOfACrawl`、`tests/test_sharded_scheduler.py` 里晚启动的节点那一条，以及 `TestACrawlInShardsOnAServer` 里对真实 Redis 的一条。
- **自动限速的惩罚在重试的间隙被忘掉**：给 `1.0.0` 跑发版前的门禁时找出来的。Windows 上的全量测试里 `tests/test_autothrottle.py` 有一条端到端用例失败（连续两次 503 之后的间隔是 0.25 秒，应当是 0.5 秒），三个 Linux 容器都通过；用探针把事件顺序打出来，在不加载的机器上也复现了：下载器回收空闲槽位的那一步恰好落在「被拒绝的请求交回引擎」和「重试被取走」之间，重试拿到一个间隔归零的新槽位。已修：下载器记着每个槽位键上一次的间隔，新建的槽位接着用（见 `CHANGELOG.md`）。回归测试是 `tests/test_downloader_slots.py` 里新建槽位接着用间隔的一条和 `tests/test_autothrottle.py` 里惩罚跨过空闲间隙的一条；「低于目标延迟的站点不被拖慢」那条端到端用例原先靠槽位被回收时间隔归零才成立，现在让爬虫先直接向处理器要一页（建 HTTP 客户端的时间不算站点的延迟），再看间隔。
- **UA / TLS 指纹联动**：9.1 的 P6 里原先没做的最后一项。curl_cffi 模仿浏览器时，请求现在带该浏览器自己的 `User-Agent` 和 `sec-ch-ua*`（`CURL_IMPERSONATE_USER_AGENT`，默认开启，单请求 `meta["impersonate_user_agent"]` 可改），见第 5 节和[代理池与反爬检测 §3.1](./anti-block.md#31-ua-与-tls-指纹联动)；测试在 `tests/test_fingerprints.py`。
- **抓取进程里的 `json` 被 ujson 替换**：`CrawlerProcess.start()` 曾把 `json.loads` / `json.dumps` 换成 ujson 的（从 aioscpy 继承来的做法），同一进程里跑过一次抓取之后 `json.load()` 报 `TypeError`，解析失败抛的 `ujson.JSONDecodeError` 也接不住。现在不再替换，`ujson` 不再是依赖，抓取写出去的 JSON 文本仍是紧凑格式（见 `CHANGELOG.md`）；测试是 `tests/test_json_text.py`。

---

## 10. 与主要对手的一句话对比

| 框架 | 一句话对比 |
|---|---|
| **Scrapy** | 生态最强、大规模静态爬首选；JS 渲染依赖插件，不是原生混合 |
| **scrapy-playwright** | 插件外挂，受 Scrapy 原有调度限制 |
| **Crawlee** | 成熟浏览器优先，Node 生态，Python 开发者迁移成本高 |
| **aioscpy** | async 复刻 Scrapy，偏向 HTTP，浏览器渲染不是原生一等公民 |
| **Aiofox（目标）** | Python 生态、原生「HTTP 优先，浏览器按需」混合框架 |

---

## 附录 A：与 ROADMAP 的对应关系

根目录 [ROADMAP.md](../ROADMAP.md) 是按版本编排的迭代计划（`v0.1.x` MVP → `v0.2.x` → `v0.3.x ~ v1.0.0`），本文是按差距编排的工程 backlog，两者描述的是同一批工作：

| 本文优先级 | 对应 ROADMAP 条目 |
|---|---|
| P1 浏览器池 + 混合调度策略 | `v0.1.x` Core Hybrid Scheduler（浏览器池、统一路由、资源拦截、会话隔离、异常兜底）；`v0.2.x` Browser Capabilities（交互封装、指纹配置、上下文级代理绑定） |
| P2 持久队列 + 断点续爬、基础去重 | `v0.1.x` Basic Scheduler（`MemoryDupeFilter`）；`v0.2.x` Persistence & Resume（`RedisDupeFilter`、断点续爬）；`v0.3.x ~ v1.0.0` Distributed Crawling（分片调度器、节点状态） |
| P3 标准中间件、重试、限速 | `v0.1.x` Basic Scheduler（按域名 slot、`RetryMiddleware`、运行时可调并发）；`v0.2.x` Middleware & Caching；`v0.3.x` Extra Features（AutoThrottle、可插拔缓存后端、第三方插件模板） |
| P4 Item 与 Pipeline 导出 | `v0.1.x` Data Model & Export（Item、JSONL / CSV 导出打通 `-o` / `-O` / `-t`）；`v0.2.x` Pipeline Extensions（文件 / 图片下载、MongoDB / MySQL 参考管道） |
| P5 文档、示例、CLI、调试 shell | `v0.1.x` Minimal CLI、Documentation & Examples；`v0.2.x` Debugging & Engineering Quality（`aiofox shell`、请求快照、类型注解、集成测试）；`v0.3.x` Community & Deployment |
| P6 代理健康、指纹、监控指标 | `v0.3.x` Anti-Crawling & Proxy Pool、Observability |

## 附录 B：核实中发现的现有缺陷

以下不是「差距」，而是核实 `a367b42` 时发现的已有功能问题。它们均已随 `v0.1.x` 的实现修复（见 [CHANGELOG](../CHANGELOG.md) › 0.2.0），保留在此作为记录：

| 缺陷 | 位置 | 现象 |
|---|---|---|
| ✅ 已修复：自适应并发开启即崩溃 | `aiofox/middleware/adaptive_concurrency.py:36`、`aiofox/crawler.py:34` | `ADAPTIVE_CONCURRENCY_ENABLED = True` 时启动抛 `TypeError: Trying to modify an immutable Settings object`；并发值在 `Downloader` 启动后不再读取，即使修掉冻结问题也不会生效 |
| ✅ 已修复：`-o` / `-O` / `-t` 静默无效 | `aiofox/commands/__init__.py:110-115` | 选项出现在 `--help` 中，但没有任何代码读取它们 |
| ✅ 已修复：按域名并发未生效 | `aiofox/core/downloader/__init__.py:78-79` | 配置项名为 `_PER_DOMAIN` / `_PER_IP`，实际是单个全局 Slot |
| ✅ 已修复：去重未生效 | `aiofox/queue/convert.py:38` | `dont_filter` 被序列化，但从未被判断 |
| ✅ 已修复：`--logfile` 路径被忽略 | `aiofox/commands/__init__.py`、`aiofox/utils/log.py` | 选项把路径写进 `LOG_FILE`，日志实际写往 `LOG_FILENAME`；`-L` / `--nolog` / `-s LOG_LEVEL` 也因日志只在导入时配置而不生效 |
| ✅ 已修复：回调不带 `yield` 时解析器死循环 | `aiofox/core/scraper.py` | 普通协程回调（非异步生成器）让 `handle_spider_output` 无限报错（端到端覆盖见 `tests/test_crawl_e2e.py` 的 `PlainCallbackSpider`） |
| ✅ 已修复：中间件重试后仍调用 Spider 钩子 | `aiofox/core/downloader/__init__.py` | 中间件返回重试 `Request` 后，Spider 的 `process_response` / `process_exception` 仍被调用并拿到 `Request` |
| ✅ 已修复：被丢弃的 Item 仍计为已抓取 | `aiofox/core/scraper.py` | Pipeline 抛出 `DropItem` 后 `item` 未绑定引发二次报错，且该 Item 仍触发 `item_scraped`（端到端覆盖见 `tests/test_crawl_e2e.py` 的 `DropBPipeline`） |

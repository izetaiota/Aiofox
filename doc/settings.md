# 配置项完全参考手册

Aiofox 的配置系统由 `aiofox/settings/` 实现，默认值定义在 `aiofox/settings/default_settings.py`。

---

## 1. 配置加载优先级

Aiofox 使用带优先级的 `Settings` 对象，数值越高优先级越高：

| 优先级名称 | 数值 | 来源 |
|---|---|---|
| `default` | `0` | 框架内置 `aiofox/settings/default_settings.py` |
| `command` | `10` | CLI 子命令的 `default_settings` |
| `addon` | `15` | `PLUGINS` 里点名的插件写入的配置（不管插件自己要哪个优先级，见[插件](./plugins.md)） |
| `project` | `20` | 项目 `settings.py` 与 `AIOFOX_*` 环境变量 |
| `spider` | `30` | Spider 类属性 `custom_settings` |
| `cmdline` | `40` | CLI 命令行 `-s NAME=VALUE` / `-L` / `--logfile` 等参数 |

### 环境变量说明

| 环境变量 | 说明 |
|---|---|
| `AIOFOX_SETTINGS_MODULE` | 指定项目 settings 模块路径（如 `myproject.settings`），供 `inside_project()` 识别项目环境 |
| `AIOFOX_PROJECT` | 对应 `aiofox.cfg` 中 `[settings]` 节的键名，默认 `default` |
| `SETTINGS_MODULE` | `init_env()` 解析 `aiofox.cfg` 后自动写入的 settings 模块环境变量 |
| `AIOFOX_<SETTING_NAME>` | 可在运行前临时覆盖任意配置项（如 `AIOFOX_DOWNLOAD_DELAY=2`、`AIOFOX_DOWNLOAD_HANDLER=...`），会触发 `AiofoxDeprecationWarning` 提示 |

> **重要提示**：`SCHEDULER` 与 `DOWNLOAD_HANDLER` 在 `get_project_settings()` 阶段同步到 `DI_CONFIG['scheduler']` 与 `DI_CREATE_CLS['downloader_handler']`。因此切换调度器或下载器时，建议在项目 `settings.py` 或 `AIOFOX_*` 环境变量中配置，而非仅写在 `Spider.custom_settings` 中。

---

## 2. 全量配置项说明

### 2.1 基础与爬虫配置

| 配置项 | 默认值 | 说明 |
|---|---|---|
| `BOT_NAME` | `"aiofox"` | 项目 / 机器人名称，用于 CLI 标题、默认日志文件名等 |
| `SPIDER_MODULES` | 项目模板 `['spiders']` | 项目爬虫模块搜索路径列表 |
| `NEWSPIDER_MODULE` | 项目模板 `'spiders'` | `aiofox genspider` 生成新爬虫的目标包 |
| `SPIDER_IDLE` | `False` | `False` 时队列空即自动结束；`True` 时保持常驻等待新任务（配合 Redis 分布式使用） |
| `TEMPLATES_DIR` | 未设置（默认包内 `templates/`） | 自定义 `startproject` / `genspider` 模板目录 |
| `COMMANDS_MODULE` | 未设置 | 加载自定义 CLI 子命令的模块路径 |
| `EDITOR` | 继承系统环境变量 `EDITOR` | CLI 启动时由 `cmdline.py` 自动从环境注入 |

### 2.2 并发与下载限速

| 配置项 | 默认值 | 说明 |
|---|---|---|
| `CONCURRENT_REQUESTS` | `16` | 全局最大排队请求数上限（超过则触发下载器背压）；开启自适应并发后可在运行期被调节 |
| `CONCURRENT_REQUESTS_PER_DOMAIN` | `8` | 每个「下载 Slot」的并发数。Slot 默认**按请求主机名划分**（可用 `meta["download_slot"]` 自定义分组键），不同域名互不占用并发额度；`CONCURRENT_REQUESTS_PER_IP == 0` 时生效 |
| `CONCURRENT_REQUESTS_PER_IP` | `0` | 非 `0` 时覆盖 `CONCURRENT_REQUESTS_PER_DOMAIN` 作为每个 Slot 的并发度（Slot 仍按主机名或 `download_slot` 划分，不自动解析 IP） |
| `CONCURRENT_ITEMS` | `16` | `Scraper` 同时处理输出项（Item / 新 Request）的最大并发信号量 |
| `DOWNLOAD_DELAY` | `0` | **同一 Slot** 内前后两次发起请求之间的基础延迟（秒），不同域名互不影响 |
| `RANDOMIZE_DOWNLOAD_DELAY` | `True` | 为 `True` 时实际延迟在 `[0.5 * DOWNLOAD_DELAY, 1.5 * DOWNLOAD_DELAY]` 之间随机 |
| `DOWNLOAD_TIMEOUT` | `20` | 单次 HTTP 请求超时时间（秒） |

### 2.3 自适应并发控制（`AdaptiveConcurrencyMiddleware`)

开启后，中间件按滑动窗口内的平均响应耗时周期性计算新的并发数，并通过 `Downloader.set_total_concurrency()` **直接作用于运行中的下载器**（不会回写已冻结的 `Settings`）：全局上限取新值本身，各 Slot 的并发按「新值 / `CONCURRENT_REQUESTS`」等比缩放（最小为 1）。

| 配置项 | 默认值 | 说明 |
|---|---|---|
| `ADAPTIVE_CONCURRENCY_ENABLED` | `False` | 是否开启根据响应耗时自动调节并发 |
| `ADAPTIVE_CONCURRENCY_TARGET_RESPONSE_TIME` | `1.0` | 目标平均响应时间（秒）；实际耗时越低并发越往上限提升，反之下降 |
| `ADAPTIVE_CONCURRENCY_MIN_REQUESTS` | `8` | 自动调节允许的最小并发数 |
| `ADAPTIVE_CONCURRENCY_MAX_REQUESTS` | `32` | 自动调节允许的最大并发数 |
| `ADAPTIVE_CONCURRENCY_WINDOW_SIZE` | `20` | 滑动平均统计窗口大小（最近 N 次请求） |
| `ADAPTIVE_CONCURRENCY_ADJUSTMENT_INTERVAL` | `10` | 两次并发调节之间的最小时间间隔（秒） |

自动限速（`AutoThrottleMiddleware`，权重 805，见[内置中间件与缓存 §10](./middlewares.md#10-自动限速autothrottle)）调的是另一个量：每个域名隔多久发出一个请求，跟着这个域名自己的响应延迟走。

| 配置项 | 默认值 | 说明 |
|---|---|---|
| `AUTOTHROTTLE_ENABLED` | `False` | 是否开启自动限速 |
| `AUTOTHROTTLE_TARGET_CONCURRENCY` | `8` | 每个域名希望保持在途的请求数 |
| `AUTOTHROTTLE_TARGET_LATENCY` | `1.0` | 目标延迟（秒）；比它快的站点也按这个延迟对待，所以一个域名每秒最多被问 `目标并发 / 目标延迟` 次 |
| `AUTOTHROTTLE_MIN_DELAY` | `0.0` | 间隔下限（秒）；`DOWNLOAD_DELAY` 同样是下限 |
| `AUTOTHROTTLE_MAX_DELAY` | `60.0` | 间隔上限（秒） |
| `AUTOTHROTTLE_WINDOW_SIZE` | `20` | 每隔多少个响应调一次间隔 |
| `AUTOTHROTTLE_PENALTY` | `2.0` | 被拒绝或失败时间隔乘以的系数 |
| `AUTOTHROTTLE_PENALTY_STATUS_CODES` | `[429, 500, 502, 503, 504]` | 触发惩罚的状态码 |
| `AUTOTHROTTLE_DEBUG` | `False` | 每次调整间隔时打一条 INFO 日志 |

### 2.4 引擎节拍与内存管理

| 配置项 | 默认值 | 说明 |
|---|---|---|
| `TASK_BEAT_ACTIVE_SLEEP` | `0.2` | 调度队列有请求时，每轮 `task_beat` 的休眠间隔（秒） |
| `TASK_BEAT_IDLE_SLEEP` | `1.0` | 调度队列为空或触发背压时，`task_beat` 的休眠间隔（秒） |
| `TASK_BEAT_BATCH_SIZE` | `100` | 单次 `task_beat` 从调度器批量拉取的最大请求数 |
| `SCRAPER_SLOT_MAX_ACTIVE_SIZE` | `5000000` | 解析器内存中待处理响应体的最大字节数（约 5 MB），超过触发背压 |
| `GC_ENABLED` | `True` | 是否启用心跳周期内的自动垃圾回收 |
| `GC_FREQUENCY` | `10` | 每隔多少次心跳（每次心跳 5 秒）执行一次 `gc.collect()` |

### 2.5 下载器与 TLS 配置

| 配置项 | 默认值 | 说明 |
|---|---|---|
| `DOWNLOAD_HANDLER` | `"aiofox.core.downloader.handlers.httpx.HttpxDownloadHandler"` | HTTP 下载后端类路径，详见 [核心组件指南](./components.md) |
| `DOWNLOAD_KEEP_ALIVE` | `True` | httpx / aiohttp / requests / curl_cffi 处理器在请求之间复用连接，到爬虫结束时才关闭；`False` 时每个请求新建并随即关闭。请求头、请求体、Cookie、超时、重定向仍按请求传递，详见[核心组件指南 1.2 节](./components.md) |
| `DOWNLOAD_TLS_VERIFY` | `True` | 是否校验 HTTPS 证书，对 httpx / aiohttp / requests / curl_cffi 处理器生效。`False` 时跳过校验，并在首次请求前记一条 WARNING；对浏览器请求不生效 |
| `TLS_CIPHERS` | `False` | 为 `True` 时启用随机 TLS 加密套件（`anti_useragent.utils.cipers.generate_cipher`）或 `curl_cffi` 浏览器指纹模拟；httpx / aiohttp 处理器开启后按 4 个加密套件各留一组客户端，请求随机选一组 |
| `CURL_IMPERSONATE` | `None` | `curl_cffi` 处理器模仿的浏览器，如 `"chrome124"`；列表时每个请求随机选一个。不设置时只有 `TLS_CIPHERS = True` 才模仿（内置的一组浏览器里随机）。可被单请求 `meta["impersonate"]` 覆盖（`False` 表示这个请求不模仿），见[代理池与反爬检测](./anti-block.md) |
| `CURL_IMPERSONATE_USER_AGENT` | `True` | 模仿浏览器的请求带该浏览器自己的 `User-Agent` 和 `sec-ch-ua*`，请求自带的这几个请求头（`USER_AGENT`、`DEFAULT_HEADERS` 给的或爬虫写的）不发；`False` 时发请求自己的 `User-Agent`。单请求用 `meta["impersonate_user_agent"]` 改，见[代理池与反爬检测 §3.1](./anti-block.md#31-ua-与-tls-指纹联动) |

### 2.6 调度器与分布式队列配置

| 配置项 | 默认值 | 说明 |
|---|---|---|
| `SCHEDULER` | `"aiofox.core.scheduler.memory.MemoryScheduler"` | 调度器类路径；分布式切换为 `"aiofox.core.scheduler.redis.RedisScheduler"`，要分片用同模块的 `"aiofox.core.scheduler.redis.ShardedRedisScheduler"` |
| `QUEUE_KEY` | `"%(spider)s:requests"` | Redis 请求队列 Key 模板，`%(spider)s` 会被替换为 `spider.name` |
| `REDIS_WORKER_TTL` | `30` | `RedisScheduler` worker 多少秒没有心跳即视为死亡，其在途的请求会被其它存活 worker 立即放回队列；一轮抓取已入队的起始请求也在最后一个 worker 失去心跳这么久之后过期，之后启动的 worker 算新一轮（见[断点续爬与 Redis](./persistence.md)第 3 节） |
| `REDIS_INFLIGHT_TIMEOUT` | `600` | 存活 worker 的请求在途超过该秒数后也放回队列（用于卡死的请求）；`0` 关闭该回收。必须大于单个请求可能占用的最长时间（含重试），否则正常处理的请求会被重复抓取 |
| `REDIS_URI` | 未设置（注释示例） | Redis 连接 URI，如 `"redis://:password@127.0.0.1:6379/1"`，优先级高于 `REDIS_TCP` |
| `REDIS_TCP` | 未设置（注释示例） | Redis 字典连接参数：`{"host": "...", "port": 6379, "password": "...", "db": 1}` |
| `SHARD_COUNT` | `1` | 分片数（`ShardedRedisScheduler`）：一次抓取分成几片，每片一个队列 `<QUEUE_KEY>:<分片号>`；`1` 时不分片，队列键就是 `QUEUE_KEY`。每个节点都要一样，见[分布式分片与节点状态](./distributed.md) |
| `SHARD_ID` | `None` | 本节点负责的分片编号（`0` 到 `SHARD_COUNT - 1`），启动时给：`-s SHARD_ID=1`。`SHARD_COUNT > 1` 而没给（或不是一个合法编号）时抓取不启动 |
| `SHARD_BY` | `"domain"` | 请求按什么归片：`"domain"`（下载槽位的键，一个站点总在同一个节点手里）或 `"request"`（请求指纹，页面均匀打散） |
| `NODE_STATUS_ENABLED` | `False` | 节点是否把自己的状态写进 Redis（`NodeStatus` 扩展），供 `aiofox nodes` 查看 |
| `NODE_STATUS_INTERVAL` | `5` | 运行中的节点几秒写一次状态；`0` 或负数等于关闭 |
| `NODE_STATUS_TTL` | `3600` | 结束的节点在 Redis 里保留多少秒 |
| `NODE_STATUS_KEY` | `"%(spider)s:nodes:"` | 节点状态的键前缀，`%(spider)s` 替换为爬虫名，节点 id 接在后面 |
| `RABBITMQ_TCP` | 未设置（注释示例） | RabbitMQ 队列连接参数字典（供独立调用 `aiofox.queue.rabbitmq` 使用） |

> Redis 队列带取出确认与在途回收：请求处理完才算完成，worker 被强杀不会丢单。机制与键布局见[断点续爬与 Redis](./persistence.md)。

### 2.7 日志配置

Aiofox 底层采用 `loguru` 记录彩色结构化日志：

| 配置项 | 默认值 | 说明 |
|---|---|---|
| `LOG_LEVEL` | `"DEBUG"` | 控制台与文件日志级别；`CrawlerProcess` 启动时按最终配置重配 logger，因此 `-L` / `-s LOG_LEVEL=` 对本次抓取立即生效 |
| `LOG_ENABLED` | 未显式设（CLI 控制） | 由 CLI `-L` / `--logfile` 设为 `True`，`--nolog` 设为 `False`（`False` 时移除全部日志处理器） |
| `LOG_ICON` | `True` | 是否在支持 Unicode 的控制台输出日志级别图标（自动检测终端编码能力，不支持时自动回退无图标格式，Windows 下自动修正 VS16 emoji 宽度） |
| `LOG_FILE` | `False` | 为 `True` 时同时写入文件日志（命令行 `--logfile FILE` 会设为 `True` 并把 `LOG_FILENAME` 改为该路径） |
| `LOG_FILE_ICON` | `False` | 写入文件日志时是否保留级别图标（默认关闭以保持日志文件纯文本整洁） |
| `LOG_FILENAME` | `f"{BOT_NAME}.log"` | 日志文件路径 |
| `LOG_ENCODING` | `"utf-8"` | 日志文件编码 |
| `LOG_ROTATION` | `"1 week"` | `loguru` 日志轮转策略（如 `"100 MB"`、`"1 day"`） |
| `LOG_RETENTION` | `"30 days"` | 历史日志保留时长 |

### 2.8 中间件、管道、扩展与统计配置

| 配置项 | 默认值 | 说明 |
|---|---|---|
| `DOWNLOADER_MIDDLEWARES` | `{}` | 用户自定义下载器中间件 `{类路径: 权重}`，设为 `None` 可禁用基础中间件 |
| `DOWNLOADER_MIDDLEWARES_BASE` | `HttpErrorMiddleware: 50`, `UserAgentMiddleware: 400`, `AdaptiveConcurrencyMiddleware: 500`, `DefaultHeadersMiddleware: 550`, `RetryMiddleware: 550`, `RedirectMiddleware: 600`, `CookiesMiddleware: 700`, `HttpCacheMiddleware: 750`, `ProxyPoolMiddleware: 760`, `HybridRoutingMiddleware: 800`, `AutoThrottleMiddleware: 805`, `BanDetectionMiddleware: 810`, `MetricsMiddleware: 845`, `DownloaderStats: 850`, `VerboseLoggingMiddleware: 900`, `SnapshotMiddleware: 950` | 框架内置下载器中间件清单（建议勿直接覆写，通过 `DOWNLOADER_MIDDLEWARES` 增删）。其中 `AdaptiveConcurrencyMiddleware`、`RetryMiddleware`、`MetricsMiddleware`、`DownloaderStats` 默认生效，其余按需开启，见 §2.15、§2.18、§2.19、§2.20 与 §2.21 |
| `ITEM_PIPELINES` | `{}` | 用户自定义 Item 处理管道 `{类路径: 权重}`，按权重从小到大执行；管道抛出 `DropItem` 的 Item 不会被导出 |
| `ITEM_PIPELINES_BASE` | `{}` | 插件登记的 Item 管道 `{类路径: 权重}`，与 `ITEM_PIPELINES` 合并后执行；项目在 `ITEM_PIPELINES` 里写 `None` 关掉、写数字改顺序，见[插件](./plugins.md) |
| `PLUGINS` | `{}` | 要启用的插件 `{插件类路径: 任意值}`，按字典顺序生效，值不参与排序；装了包不写在这里就不生效，见[插件](./plugins.md) |
| `EXTENSIONS` | `{}` | 用户自定义扩展 `{类路径: 权重}` |
| `EXTENSIONS_BASE` | `CoreStats: 0`, `LogStats: 0`, `NodeStatus: 0`, `PrometheusExporter: 0`, `WebReporter: 0`, `FeedExporter: 500` | 框架内置扩展：`PrometheusExporter` 由 `PROMETHEUS_ENABLED` 打开（§2.19），`WebReporter` 由 `WEB_REPORT_DIR` 打开（§2.22），`NodeStatus` 由 `NODE_STATUS_ENABLED` 打开（§2.6） |
| `DOWNLOADER_STATS` | `True` | 是否启用 `DownloaderStats` 统计请求/响应字节数与状态码分布 |
| `LOGSTATS_INTERVAL` | `60.0` | `LogStats` 打印抓取速率（pages/min、items/min）、失败请求数与已用时间的时间间隔（秒），设为 `0` 关闭 |
| `STATS_CLASS` | `"aiofox.libs.statscollectors.MemoryStatsCollector"` | 统计数据收集器类 |
| `STATS_DUMP` | `True` | 爬虫关闭时是否在日志中打印完整统计字典 |

### 2.9 自动重试（`RetryMiddleware`，权重 550）

响应状态码命中 `RETRY_HTTP_CODES`，或下载抛出可重试异常（`aiofox.exceptions.TimeoutError` / `ConnectionError`、内置 `TimeoutError` / `ConnectionError` 等 `OSError`，以及 aiohttp 的连接类错误）时自动重试。每次重试的等待时间为 `RETRY_BACKOFF_BASE × 2^(n-1)`（第 1 次重试等待 `RETRY_BACKOFF_BASE` 秒），不超过 `RETRY_BACKOFF_MAX`；429 / 503 响应带 `Retry-After` 时取两者较大值。重试请求设置 `dont_filter = True`（不经过去重过滤），优先级加上 `RETRY_PRIORITY_ADJUST`，重试次数记录在 `request.meta["retry_times"]`。单请求可用 `meta["dont_retry"] = True` 关闭重试。

| 配置项 | 默认值 | 说明 |
|---|---|---|
| `RETRY_ENABLED` | `True` | 是否启用内置重试中间件 |
| `RETRY_TIMES` | `2` | 单个请求的最大重试次数 |
| `RETRY_HTTP_CODES` | `[408, 429, 500, 502, 503, 504, 522, 524]` | 触发重试的响应状态码 |
| `RETRY_PRIORITY_ADJUST` | `-1` | 每次重试对请求优先级的调整值 |
| `RETRY_BACKOFF_BASE` | `1.0` | 第 1 次重试前的等待秒数；`0` 关闭退避等待（`Retry-After` 仍生效） |
| `RETRY_BACKOFF_MAX` | `30.0` | 指数退避等待时间上限（秒） |
| `RETRY_MAX_AFTER` | `60.0` | `Retry-After` 的接受上限（秒）；服务器要求的等待时间超过该值时放弃重试 |

> 退避等待发生在该请求所在的下载 Slot 内：等待期间它仍占用一个并发位，从而对持续报错的主机形成自然的限流。

### 2.10 请求去重过滤（DupeFilter）

调度器在请求入队前调用 `DUPEFILTER_CLASS` 指定的去重过滤器；`Request.dont_filter = True` 的请求不参与去重。请求指纹由 **HTTP 方法 + 规范化后的 URL（查询参数排序、去掉 fragment）+ 请求体（`json` 或 `body`）** 计算，请求头、Cookie 与 `meta` 不参与。重复请求被丢弃并发送 `request_dropped` 信号，计入统计项 `dupefilter/filtered`。

| 配置项 | 默认值 | 说明 |
|---|---|---|
| `DUPEFILTER_CLASS` | `"aiofox.dupefilters.MemoryDupeFilter"` | 去重过滤器类路径；设为 `None` 关闭去重；多 worker 共享指纹时设为 `"aiofox.dupefilters.RedisDupeFilter"` |
| `DUPEFILTER_DEBUG` | `False` | 为 `True` 时每条被过滤的重复请求都输出 DEBUG 日志 |
| `DUPEFILTER_LOGCOUNT` | `60` | `DUPEFILTER_DEBUG = False` 时，每次抓取最多记录多少条重复请求日志 |
| `DUPEFILTER_KEY` | `"%(spider)s:dupefilter"` | `RedisDupeFilter` 的 Redis 键模板，`%(spider)s` 会被替换为 `spider.name`；配置了同一个键的所有 worker 共享同一份指纹 |
| `DUPEFILTER_TIMEOUT` | `None` | `RedisDupeFilter` 指纹自首次出现起多少秒后过期；`None` 永不过期 |

> **注意**：`MemoryDupeFilter` 的指纹集合只存在于当前进程内。在 `process_response` / `process_exception` 中返回**同一个** `Request` 来手动重试的旧写法，现在会被当作重复请求丢弃；需要手动重新调度时请设置 `dont_filter = True`（超时、连接错误与 5xx / 429 已由内置重试处理）。

### 2.11 Playwright 浏览器下载配置

仅对带 `meta["playwright"] = True` 的请求生效，其余请求始终走 `DOWNLOAD_HANDLER` 指定的 HTTP 后端。浏览器与处理器在**首个浏览器请求出现时才加载**。详见 [Playwright 浏览器渲染](./playwright.md)。

| 配置项 | 默认值 | 说明 |
|---|---|---|
| `PLAYWRIGHT_HANDLER` | `"aiofox.core.downloader.handlers.playwright.PlaywrightDownloadHandler"` | 浏览器下载处理器类路径 |
| `PLAYWRIGHT_BROWSER_TYPE` | `"chromium"` | 浏览器类型：`chromium` / `firefox` / `webkit` |
| `PLAYWRIGHT_HEADLESS` | `True` | 是否以无头模式启动浏览器 |
| `PLAYWRIGHT_LAUNCH_ARGS` | `[]` | 传给浏览器启动命令的附加参数列表 |
| `PLAYWRIGHT_MAX_PAGES` | `4` | 全局同时渲染的浏览器页面数上限（跨所有域名） |
| `PLAYWRIGHT_MAX_CONTEXTS` | `8` | 匿名请求可复用的浏览器上下文（`BrowserContext`）池上限 |
| `PLAYWRIGHT_CONTEXT_MAX_USES` | `50` | 匿名上下文渲染多少个页面后回收重建 |
| `PLAYWRIGHT_CONTEXT_IDLE_TIMEOUT` | `60` | 匿名上下文空闲多少秒后回收（后台每 1–15 秒巡检一次；`0` 表示空闲上下文在下一次巡检时即回收） |
| `PLAYWRIGHT_PAGE_TIMEOUT` | `30` | 导航、等待选择器、页面动作与截图**共用**的总时间预算（秒），预算耗尽以 `TimeoutError` 失败；可被单请求 `meta["playwright_timeout"]` 覆盖 |
| `PLAYWRIGHT_WAIT_UNTIL` | `"load"` | `page.goto()` 的默认停止条件：`load` / `domcontentloaded` / `networkidle` / `commit`；可被单请求 `meta["playwright_wait_until"]` 覆盖 |
| `PLAYWRIGHT_BLOCK_RESOURCES` | `["image", "media", "font"]` | 浏览器模式下默认拦截的资源类型；可被单请求 `meta["playwright_block_resources"]` 覆盖 |
| `PLAYWRIGHT_MAX_RESTARTS` | `1` | 浏览器崩溃后，单个请求最多触发多少次重新拉起浏览器并重试 |
| `PLAYWRIGHT_USER_AGENT` | `None` | 浏览器上下文的 User-Agent；`None` 时沿用浏览器自己的默认值 |
| `PLAYWRIGHT_VIEWPORT` | `{}` | 浏览器上下文视口，如 `{"width": 1366, "height": 768}`；空字典时沿用 Playwright 自己的默认（1280×720） |
| `PLAYWRIGHT_LOCALE` | `None` | 浏览器上下文语言，如 `"zh-CN"` |
| `PLAYWRIGHT_TIMEZONE_ID` | `None` | 浏览器上下文时区，如 `"Asia/Shanghai"` |
| `PLAYWRIGHT_EXTRA_CONTEXT_ARGS` | `{}` | 传给 `Browser.new_context()` 的其它参数，如 `{"device_scale_factor": 2}` |
| `PLAYWRIGHT_INIT_SCRIPTS` | `[]` | 每个浏览器上下文先于页面脚本运行的 JS；以 `.js` 结尾的条目是文件路径 |

以上五个「指纹」设置是每个 `new_context()` 调用的参数，全部不设置即保持 Playwright 的默认行为；初始化脚本在每个页面、每次导航时先于页面脚本运行。页面动作、截图、按请求的 Cookie / 代理见 [Playwright 浏览器渲染](./playwright.md)。

### 2.12 Item 导出（Feed Export）

`FeedExporter` 扩展监听 `item_scraped` 信号，把成功通过 Pipeline 的 Item 写入 `FEEDS` 配置的导出目标。CLI 的 `-o` / `-O` / `-t` 会写入同一配置。详见[实战场景示例手册](./examples.md)。

| 配置项 | 默认值 | 说明 |
|---|---|---|
| `FEED_ENABLED` | `True` | 是否启用导出扩展 |
| `FEEDS` | `{}` | `{URI: 选项}` 字典。URI 为本地文件路径或 `-`（标准输出），支持 `%(name)s`（爬虫名）与 `%(time)s` 占位符。选项：`format`（`jsonlines` / `csv`，别名 `json` / `jsonl` / `ndjson`；省略时按扩展名推断）、`overwrite`（默认 `False` 追加）、`fields`（导出字段及顺序）、`encoding`（默认 `utf-8`）、`export_empty_fields`（默认 `False`）、`store_empty`（默认 `True`，为 `False` 且无数据时不生成文件） |

### 2.13 依赖注入注册表（高级）

一般无需修改，仅在深度替换框架底层实现时调整：

```python
DI_CONFIG = {
    "scheduler": f"{SCHEDULER}",
    "log_formatter": "aiofox.logformatter.LogFormatter",
    "extension": "aiofox.middleware.ExtensionManager",
}

DI_CONFIG_CLS = {
    "request": "aiofox.http.Request",
    "response": "aiofox.http.TextResponse",
    "form_request": "aiofox.http.FormRequest",
    "json_request": "aiofox.http.JsonRequest",
    "logger": "aiofox.utils.log.logger",
    "log": "aiofox.utils.log",
    "exceptions": "aiofox.exceptions",
    "tools": "aiofox.utils.tools",
    "downloader_middleware": "aiofox.middleware.DownloaderMiddlewareManager",
    "item_processor": "aiofox.middleware.ItemPipelineManager",
}

DI_CREATE_CLS = {
    "crawler": "aiofox.crawler.Crawler",
    "crawler_process": "aiofox.crawler.CrawlerProcess",
    "engine": "aiofox.core.engine.ExecutionEngine",
    "spider": "aiofox.spider.Spider",
    "downloader_handler": f"{DOWNLOAD_HANDLER}",
    "stats": "aiofox.libs.statscollectors.MemoryStatsCollector",
    "scraper": "aiofox.core.scraper.Scraper",
    "downloader": "aiofox.core.downloader.Downloader",
}
```

### 2.14 断点续爬与优雅关闭

`Ctrl+C` / `SIGTERM` 走正常关闭流程：打开的爬虫以 `shutdown` 为原因关闭，在途请求放回调度器；`MemoryScheduler` 配合 `JOBDIR` 还能把队列与指纹定期落盘，中断后续爬。机制、注意事项与 Redis 多 worker 方案见[断点续爬与 Redis](./persistence.md)。

| 配置项 | 默认值 | 说明 |
|---|---|---|
| `SHUTDOWN_TIMEOUT` | `10` | `Ctrl+C` / `SIGTERM` 时最多等待每个打开的爬虫正常关闭多少秒，超时后强制取消；正常跑完的抓取 `finish_reason` 为 `finished`，被中断的为 `shutdown` |
| `JOBDIR` | `None` | 单机续爬的状态目录。设置后调度器把待下载队列、在途请求与去重指纹写入该目录的 `crawl_state.pickle`；`finish_reason` 为 `finished` 时删除状态文件，中断（`shutdown` 或进程被杀）时保留，下次用**同一个** `JOBDIR` 启动即续爬。`None` 时没有任何状态落盘 |
| `JOBDIR_SAVE_INTERVAL` | `30` | 两次状态快照之间的秒数；进程被强杀时最多损失一个间隔内的进度（快照之间完成的请求会被再抓一次） |

### 2.15 内置下载器中间件（按需开启）

以下中间件全部登记在 `DOWNLOADER_MIDDLEWARES_BASE`，各自的开关打开或参数有值时才启用，未启用时不打警告、不占开销。每条中间件的完整行为见[内置中间件与缓存](./middlewares.md)。

| 配置项 | 默认值 | 说明 |
|---|---|---|
| `DEFAULT_HEADERS` | `{}` | 补充到**缺少该头**的请求上的默认头字典；每个头的值可以是字符串、列表（按下载槽选定，同一域名始终用同一个值）或可调用对象 `f(request, spider)`。`{}` 时不补任何头；`curl_cffi` 处理器模仿浏览器的请求不用其中的 `User-Agent` 和 `sec-ch-ua*`（见 `CURL_IMPERSONATE_USER_AGENT`） |
| `USER_AGENT` | `None` | HTTP 请求的 `User-Agent`（请求已带头时不覆盖）：字符串全局使用；列表按下载槽选定并保持；或可调用对象 `f(request, spider)`。`None` 时不设置。两种请求不用它：浏览器请求的 UA 由 `PLAYWRIGHT_USER_AGENT` 决定；`curl_cffi` 处理器模仿浏览器的请求带所模仿浏览器自己的 `User-Agent`（`CURL_IMPERSONATE_USER_AGENT`，默认开启，见[代理池与反爬检测 §3.1](./anti-block.md#31-ua-与-tls-指纹联动)） |
| `REDIRECT_ENABLED` | `False` | `True` 时由 `RedirectMiddleware` 在引擎里跟随重定向（HTTP 后端自身改为不跟随，因此每个中间件都能看到 30x 响应本身）；`False` 时由下载后端直接跟随，中间件看不到中间响应 |
| `REDIRECT_MAX_TIMES` | `20` | 最多跟随重定向的次数，超过则放弃并打警告，响应原样交给回调 |
| `REDIRECT_STATUSES` | `[301, 302, 303, 307, 308]` | 触发跟随的响应状态码 |
| `COOKIES_ENABLED` | `False` | `True` 时记住响应的 `Set-Cookie` 并在此后的请求里回传（基于 `http.cookiejar`）；`False` 时不管理 Cookie |
| `COOKIES_DEBUG` | `False` | `True` 时每次发送与接收 Cookie 都打 DEBUG 日志 |
| `HTTPERROR_ENABLED` | `False` | `True` 时丢弃 2xx 以外且未被放行的响应（抛 `HttpError`，交给 `errback`），不计入爬虫错误；`False` 时所有响应照常进回调 |
| `HTTPERROR_ALLOWED_CODES` | `[]` | 2xx 之外照常交给回调的状态码；也可按爬虫 `handle_httpstatus_list` / 按请求 `meta["handle_httpstatus_list"]` 放行 |
| `AUTO_BROWSER_ENABLED` | `False` | `True` 时，响应表明页面需要 JavaScript 的请求自动改走浏览器重抓一次（带 `meta["playwright"] = True`，只路由一次） |
| `AUTO_BROWSER_URL_PATTERNS` | `[]` | 响应 URL 命中任一正则即路由到浏览器 |
| `AUTO_BROWSER_STATUS_CODES` | `[]` | 响应状态码在列表里即路由 |
| `AUTO_BROWSER_MISSING_SELECTORS` | `[]` | CSS 选择器列表：页面里**一个都**找不到时路由（只检查 HTML 响应）。三条规则命中任意一条即路由，另可用爬虫钩子 `needs_browser(response)` 自行判断 |
| `HTTPCACHE_ENABLED` | `False` | `True` 时重复请求直接读缓存，命中响应带 `cached` 标志；`False` 时全部照常下载 |
| `HTTPCACHE_DIR` | `"httpcache"` | 缓存目录（相对工作目录），按爬虫名分子目录；只有磁盘存储用到 |
| `HTTPCACHE_EXPIRATION_SECS` | `0` | 缓存多少秒后过期并重新下载；`0` 永不过期。存在 Redis 里时同时是 Redis 的过期时间 |
| `HTTPCACHE_IGNORE_HTTP_CODES` | `[429, 500, 502, 503, 504]` | 这些状态码的响应不缓存 |
| `HTTPCACHE_IGNORE_SCHEMES` | `['file']` | 这些 URL 协议的请求不缓存 |
| `HTTPCACHE_POLICY` | `"aiofox.libs.httpcache.DummyPolicy"` | 缓存策略类路径：决定缓存什么、何时使用（实现 `CachePolicy` 接口可自定义） |
| `HTTPCACHE_STORAGE` | `"aiofox.libs.httpcache.FileSystemCacheStorage"` | 缓存存储类路径：决定存在哪里。换成 `"aiofox.libs.httpcache.RedisCacheStorage"` 存进 Redis（连接取 `REDIS_URI` / `REDIS_TCP`），见[内置中间件与缓存 §7](./middlewares.md#7-http-缓存) |
| `HTTPCACHE_KEY` | `"%(spider)s:httpcache"` | 存在 Redis 里时的键前缀 |

### 2.16 文件与图片管道

`FilesPipeline` / `ImagesPipeline` 需要在 `ITEM_PIPELINES` 里显式注册；`FILES_STORE` / `IMAGES_STORE` 未设置时对应管道不启用。文件名是内容的 SHA-1，下载经由引擎（`engine.download`），下载器中间件照常生效。用法与定制见[文件与图片管道](./pipelines.md)。

| 配置项 | 默认值 | 说明 |
|---|---|---|
| `FILES_STORE` | `None` | 文件保存目录；设置后 `FilesPipeline` 才启用 |
| `FILES_URLS_FIELD` | `"file_urls"` | 列出待下载 URL 的 Item 字段 |
| `FILES_RESULT_FIELD` | `"files"` | 接收下载记录（`path` / `checksum` / `status` 等）的 Item 字段 |
| `IMAGES_STORE` | `None` | 图片保存目录；设置后 `ImagesPipeline` 才启用 |
| `IMAGES_URLS_FIELD` | `"image_urls"` | 列出待下载图片 URL 的 Item 字段 |
| `IMAGES_RESULT_FIELD` | `"images"` | 接收图片记录的 Item 字段 |
| `IMAGES_THUMBS` | `{}` | 缩略图尺寸 `{名称: (宽, 高)}`，如 `{"small": (50, 50), "big": (270, 270)}`；需要 Pillow，未安装时不起作用 |
| `IMAGES_MIN_WIDTH` | `0` | 宽度小于该值的图片不保存；需要 Pillow |
| `IMAGES_MIN_HEIGHT` | `0` | 高度小于该值的图片不保存；需要 Pillow |
| `CONCURRENT_MEDIA_REQUESTS` | `16` | 同时进行的文件 / 图片下载数上限（跨该管道的所有 Item） |

### 2.17 数据库管道（MongoDB / MySQL）

`MongoPipeline` / `MySQLPipeline` 需要在 `ITEM_PIPELINES` 里显式注册，并装上 `aiofox[mongodb]` / `aiofox[mysql]`；没设数据库（`MONGO_URI` / `MONGO_DATABASE`、`MYSQL_DB`）时管道不启用。Item 攒批写入，发不出去的批次留着重试，数据库明确拒绝的条目才放弃。用法、唯一键、写失败时的行为与自定义存储见[数据库管道](./databases.md)。

| 配置项 | 默认值 | 说明 |
|---|---|---|
| `MONGO_URI` | `None` | MongoDB 连接地址；与 `MONGO_DATABASE` 都设置后管道才启用 |
| `MONGO_DATABASE` | `None` | MongoDB 数据库名 |
| `MONGO_COLLECTION` | `"%(spider)s"` | MongoDB 集合名，可用 `%(spider)s` 代入爬虫名 |
| `MONGO_UNIQUE_KEY` | `None` | 唯一键所在的 Item 字段：每个值只存一条文档，后来的覆盖先来的 |
| `MONGO_BATCH_SIZE` | `100` | 攒够多少个 Item 写一批 |
| `MONGO_FLUSH_INTERVAL` | `5` | 不满一批时每隔多少秒写一次，`0` 为不定时写 |
| `MYSQL_HOST` | `"127.0.0.1"` | MySQL 服务器地址 |
| `MYSQL_PORT` | `3306` | MySQL 端口 |
| `MYSQL_USER` | `None` | MySQL 用户名，不设则由驱动决定 |
| `MYSQL_PASSWORD` | `""` | MySQL 密码 |
| `MYSQL_DB` | `None` | MySQL 数据库名；设置后管道才启用 |
| `MYSQL_TABLE` | `"%(spider)s"` | MySQL 表名，不存在时自动建；字母、数字、下划线，最多 59 个字符 |
| `MYSQL_CHARSET` | `"utf8mb4"` | MySQL 连接与表的字符集 |
| `MYSQL_CONNECT_ARGS` | `{}` | 传给 `pymysql.connect()` 的其他参数 |
| `MYSQL_UNIQUE_KEY` | `None` | 唯一键所在的 Item 字段：每个值只存一行，后来的覆盖先来的 |
| `MYSQL_BATCH_SIZE` | `100` | 攒够多少个 Item 写一批 |
| `MYSQL_FLUSH_INTERVAL` | `5` | 不满一批时每隔多少秒写一次，`0` 为不定时写 |

### 2.18 调试工具

两个以中间件形式实现的调试开关，以及 shell 命令的配套快照。完整用法见[调试工具](./debugging.md)。

| 配置项 | 默认值 | 说明 |
|---|---|---|
| `VERBOSE_LOGGING` | `False` | `True` 时以 DEBUG 级别记录每个请求与响应的头和正文（配合 `-L DEBUG` 查看） |
| `VERBOSE_LOGGING_MAX_BODY` | `2048` | 每个正文最多记录多少字符，超出部分以 `… (N more characters)` 提示 |
| `SNAPSHOT_DIR` | `None` | 快照目录；设置后每个响应连同其请求存为一个 pickle 文件（按「方法 + URL」哈希命名），可用 `aiofox shell --snapshot FILE` 离线打开。`None` 时不存快照 |

### 2.19 运行指标与 Prometheus

`MetricsMiddleware`（权重 845）默认开启，按爬虫和域名记录尝试、响应、失败与耗时；`PrometheusExporter` 扩展按需开启，把这些指标以 Prometheus 文本格式暴露出来。内置指标的清单、`crawler.metrics` 的读取与自定义指标写法见[运行指标与 Prometheus](./metrics.md)。

| 配置项 | 默认值 | 说明 |
|---|---|---|
| `METRICS_ENABLED` | `True` | 是否启用 `MetricsMiddleware`；`False` 时不再记录内置指标 |
| `METRICS_MAX_DOMAINS` | `1000` | 拥有自己域名标签的主机名个数，超出部分记为 `other` |
| `PROMETHEUS_ENABLED` | `False` | 是否启动 Prometheus 端点；一个进程只有一个，随第一个启用的爬虫启动、最后一个结束而关闭 |
| `PROMETHEUS_HOST` | `"127.0.0.1"` | 端点监听的地址 |
| `PROMETHEUS_PORT` | `8080` | 端点端口，`0` 表示由系统分配（实际端口见日志）；端口被占用时记一条 ERROR，抓取照常进行 |
| `PROMETHEUS_PATH` | `"/metrics"` | 端点路径 |

### 2.20 代理池

`ProxyPoolMiddleware`（权重 760）给每个请求分配一个代理，连接出错时立即换一个。来源、策略、健康检查和各处理器对代理协议的支持见[代理池](./anti-block.md#1-代理池)。

| 配置项 | 默认值 | 说明 |
|---|---|---|
| `PROXY_POOL_ENABLED` | `False` | 启用代理池中间件 |
| `PROXY_LIST` | `[]` | 代理列表：`host:port`、`user:pass@host:port` 或带协议的完整地址 |
| `PROXY_LIST_FILE` | `None` | 代理文件路径，每行一个 |
| `PROXY_LIST_URL` | `None` | 代理接口地址：每行一个，或 JSON 数组 |
| `PROXY_REFRESH_INTERVAL` | `300` | 重新读取 `PROXY_LIST_URL` 的间隔（秒），`0` 只在启动时读一次 |
| `PROXY_SCHEME` | `"http"` | 没写协议的代理按它补全：`http` / `https` / `socks5` / `socks5h` |
| `PROXY_STRATEGY` | `"round_robin"` | `round_robin` / `random` / `fastest` |
| `PROXY_MAX_FAILURES` | `3` | 连续失败多少次后暂停一个代理 |
| `PROXY_BAN_TIME` | `300` | 代理暂停多少秒后再给一次机会 |
| `PROXY_HEALTHCHECK_URL` | `None` | 健康检查地址；设置后每 `PROXY_HEALTHCHECK_INTERVAL` 秒经每个代理请求一次 |
| `PROXY_HEALTHCHECK_INTERVAL` | `30` | 两轮健康检查的间隔（秒） |
| `PROXY_HEALTHCHECK_FAILS` | `10` | 健康检查连续失败多少次后永久剔除 |
| `PROXY_RETRY_TIMES` | `2` | 一个请求最多立即换几次代理，之后交给内置重试 |
| `PROXY_ON_EXHAUSTED` | `"fail"` | 没有可用代理时：`fail` 请求以 `ProxyExhausted` 结束，`direct` 不用代理直连 |

### 2.21 反爬检测

`BanDetectionMiddleware`（权重 810）标记被站点拒绝的响应，并按 `BAN_ACTION` 换一种方式重新请求。判断规则、爬虫钩子（`is_banned` / `handle_ban`）与响应上的标记见[代理池与反爬检测](./anti-block.md)。

| 配置项 | 默认值 | 说明 |
|---|---|---|
| `BAN_DETECTION_ENABLED` | `False` | 启用反爬检测中间件 |
| `BAN_STATUS_CODES` | `[403, 429]` | 命中即判为封禁的状态码 |
| `BAN_PATTERNS` | `[]` | 在响应正文里查找的正则（不区分大小写） |
| `BAN_SELECTORS` | `[]` | HTML 里出现即判为验证页的 CSS 选择器（只检查 HTML 响应） |
| `BAN_ACTION` | `"none"` | `none` 只标记 / `retry` 等 `BAN_RETRY_DELAY` 秒后重抓 / `proxy` 暂停当前代理并换一个重抓 / `browser` 改走浏览器重抓 |
| `BAN_RETRY_DELAY` | `5` | `retry` 之前等待的秒数；429 / 503 带 `Retry-After` 时取两者中较长的，不超过 `RETRY_MAX_AFTER` |
| `BAN_MAX_DIVERT` | `1` | 每个请求最多重新请求几次，之后响应带着标记原样交给回调 |

### 2.22 Web UI 与抓取进度上报

`aiofox web` 在浏览器里启动、观察和停止一个项目的爬虫；扩展 `WebReporter` 让每一次抓取把进度写进一个目录，供界面（或自己的脚本）读取。页面、任务目录、接口与安全说明见[Web UI](./webui.md)。

| 配置项 | 默认值 | 说明 |
|---|---|---|
| `WEB_REPORT_DIR` | `None` | 抓取上报进度的目录：每次抓取在它下面建一个子目录，写 `job.json`、`status.json`、`items.jsonl`（和 `log.txt`）。`None` 时不启用上报；相对路径相对抓取进程的工作目录 |
| `WEB_REPORT_ID` | `None` | 上报到哪个子目录；`None` 时新建一个，名字是「日期-时间-爬虫名-随机码」。`aiofox web` 启动任务时指定它，不要写在 `settings.py` 里 |
| `WEB_REPORT_INTERVAL` | `1.0` | 两份进度快照之间的秒数 |
| `WEB_REPORT_LOG` | `True` | 抓取的日志另写一份到它的任务目录的 `log.txt` |
| `WEB_REPORT_ITEMS` | `200` | `items.jsonl` 保留的最新 Item 数 |
| `WEB_HOST` | `"127.0.0.1"` | 界面的监听地址；不是回环地址时，`WEB_PASSWORD` 必须是自己设置的一个（不能为空，也不能还是默认值） |
| `WEB_PORT` | `8090` | 界面的端口，`0` 表示由系统分配 |
| `WEB_USERNAME` | `"aiofox"` | 登录界面的账号 |
| `WEB_PASSWORD` | `"aiofox"` | 登录界面的密码；为空时不设密码、不需要登录，只允许监听本机地址 |
| `WEB_OPEN_BROWSER` | `True` | 界面启动时打开浏览器 |
| `WEB_JOBS_DIR` | `".aiofox/jobs"` | 任务目录（相对项目目录）；要看到在别处启动的抓取，把 `WEB_REPORT_DIR` 设成同一个目录 |
| `WEB_KEEP_JOBS` | `100` | 界面启动时保留的已结束任务数，更旧的删除 |
| `WEB_STOP_TIMEOUT` | `10` | 停止任务后等它自己结束的秒数，之后才中断、终止、强杀 |

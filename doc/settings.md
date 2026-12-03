# 配置项完全参考手册

Aiofox 的配置系统由 `aiofox/settings/` 实现，默认值定义在 `aiofox/settings/default_settings.py`。

---

## 1. 配置加载优先级

Aiofox 使用带优先级的 `Settings` 对象，数值越高优先级越高：

| 优先级名称 | 数值 | 来源 |
|---|---|---|
| `default` | `0` | 框架内置 `aiofox/settings/default_settings.py` |
| `command` | `10` | CLI 子命令的 `default_settings` |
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
| `REQUESTS_SESSION_STATS` | `False` | 仅对 `AioHttpDownloadHandler` 生效：`True` 时复用持久 `ClientSession`，`False` 时每次请求独立 Session |
| `TLS_CIPHERS` | `False` | 为 `True` 时启用随机 TLS 加密套件（`anti_useragent.utils.cipers.generate_cipher`）或 `curl_cffi` 浏览器指纹模拟 |

### 2.6 调度器与分布式队列配置

| 配置项 | 默认值 | 说明 |
|---|---|---|
| `SCHEDULER` | `"aiofox.core.scheduler.memory.MemoryScheduler"` | 调度器类路径；分布式切换为 `"aiofox.core.scheduler.redis.RedisScheduler"` |
| `QUEUE_KEY` | `"%(spider)s:requests"` | Redis 请求队列 Key 模板，`%(spider)s` 会被替换为 `spider.name` |
| `REDIS_URI` | 未设置（注释示例） | Redis 连接 URI，如 `"redis://:password@127.0.0.1:6379/1"`，优先级高于 `REDIS_TCP` |
| `REDIS_TCP` | 未设置（注释示例） | Redis 字典连接参数：`{"host": "...", "port": 6379, "password": "...", "db": 1}` |
| `RABBITMQ_TCP` | 未设置（注释示例） | RabbitMQ 队列连接参数字典（供独立调用 `aiofox.queue.rabbitmq` 使用） |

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
| `DOWNLOADER_MIDDLEWARES_BASE` | `AdaptiveConcurrencyMiddleware: 500`, `RetryMiddleware: 550`, `DownloaderStats: 850` | 框架内置下载器中间件（建议勿直接覆写，通过 `DOWNLOADER_MIDDLEWARES` 增删） |
| `ITEM_PIPELINES` | `{}` | 用户自定义 Item 处理管道 `{类路径: 权重}`，按权重从小到大执行；管道抛出 `DropItem` 的 Item 不会被导出 |
| `EXTENSIONS` | `{}` | 用户自定义扩展 `{类路径: 权重}` |
| `EXTENSIONS_BASE` | `CoreStats: 0`, `LogStats: 0`, `FeedExporter: 500` | 框架内置扩展 |
| `DOWNLOADER_STATS` | `True` | 是否启用 `DownloaderStats` 统计请求/响应字节数与状态码分布 |
| `LOGSTATS_INTERVAL` | `60.0` | `LogStats` 打印抓取速率（pages/min、items/min）的时间间隔（秒），设为 `0` 关闭 |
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
| `DUPEFILTER_CLASS` | `"aiofox.dupefilters.MemoryDupeFilter"` | 去重过滤器类路径；设为 `None` 关闭去重 |
| `DUPEFILTER_DEBUG` | `False` | 为 `True` 时每条被过滤的重复请求都输出 DEBUG 日志 |
| `DUPEFILTER_LOGCOUNT` | `60` | `DUPEFILTER_DEBUG = False` 时，每次抓取最多记录多少条重复请求日志 |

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
| `PLAYWRIGHT_PAGE_TIMEOUT` | `30` | 页面导航 + 等待选择器的总超时时间（秒） |
| `PLAYWRIGHT_WAIT_UNTIL` | `"load"` | `page.goto()` 的默认停止条件：`load` / `domcontentloaded` / `networkidle` / `commit`；可被单请求 `meta["playwright_wait_until"]` 覆盖 |
| `PLAYWRIGHT_BLOCK_RESOURCES` | `["image", "media", "font"]` | 浏览器模式下默认拦截的资源类型；可被单请求 `meta["playwright_block_resources"]` 覆盖 |
| `PLAYWRIGHT_MAX_RESTARTS` | `1` | 浏览器崩溃后，单个请求最多触发多少次重新拉起浏览器并重试 |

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

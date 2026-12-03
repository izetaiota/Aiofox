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
| `CONCURRENT_REQUESTS` | `16` | 全局最大活跃请求数上限（超过则触发下载器背压） |
| `CONCURRENT_REQUESTS_PER_DOMAIN` | `8` | 单个下载 Slot 的默认并发数（`CONCURRENT_REQUESTS_PER_IP == 0` 时生效） |
| `CONCURRENT_REQUESTS_PER_IP` | `0` | 非 0 时覆盖 `CONCURRENT_REQUESTS_PER_DOMAIN` 作为下载 Slot 并发度 |
| `CONCURRENT_ITEMS` | `16` | `Scraper` 同时处理输出项（Item / 新 Request）的最大并发信号量 |
| `DOWNLOAD_DELAY` | `0` | 每次从下载队列发起请求后的基础延迟（秒） |
| `RANDOMIZE_DOWNLOAD_DELAY` | `True` | 为 `True` 时实际延迟在 `[0.5 * DOWNLOAD_DELAY, 1.5 * DOWNLOAD_DELAY]` 之间随机 |
| `DOWNLOAD_TIMEOUT` | `20` | 单次 HTTP 请求超时时间（秒） |

### 2.3 自适应并发控制（`AdaptiveConcurrencyMiddleware`）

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
| `LOG_LEVEL` | `"DEBUG"` | 控制台与文件日志级别 |
| `LOG_ENABLED` | 未显式设（CLI 控制） | 由 CLI `-L` / `--logfile` 设为 `True`，`--nolog` 设为 `False` |
| `LOG_ICON` | `True` | 是否在支持 Unicode 的控制台输出日志级别图标（自动检测终端编码能力，不支持时自动回退无图标格式，Windows 下自动修正 VS16 emoji 宽度） |
| `LOG_FILE` | `False` | 为 `True` 时同时写入文件日志（命令行 `--logfile` 也会开启） |
| `LOG_FILE_ICON` | `False` | 写入文件日志时是否保留级别图标（默认关闭以保持日志文件纯文本整洁） |
| `LOG_FILENAME` | `f"{BOT_NAME}.log"` | 日志文件路径 |
| `LOG_ENCODING` | `"utf-8"` | 日志文件编码 |
| `LOG_ROTATION` | `"1 week"` | `loguru` 日志轮转策略（如 `"100 MB"`、`"1 day"`） |
| `LOG_RETENTION` | `"30 days"` | 历史日志保留时长 |

### 2.8 中间件、管道、扩展与统计配置

| 配置项 | 默认值 | 说明 |
|---|---|---|
| `DOWNLOADER_MIDDLEWARES` | `{}` | 用户自定义下载器中间件 `{类路径: 权重}`，设为 `None` 可禁用基础中间件 |
| `DOWNLOADER_MIDDLEWARES_BASE` | `AdaptiveConcurrencyMiddleware: 500`, `DownloaderStats: 850` | 框架内置下载器中间件（建议勿直接覆写，通过 `DOWNLOADER_MIDDLEWARES` 增删） |
| `ITEM_PIPELINES` | `{}` | 用户自定义 Item 处理管道 `{类路径: 权重}`，按权重从小到大执行 |
| `EXTENSIONS` | `{}` | 用户自定义扩展 `{类路径: 权重}` |
| `EXTENSIONS_BASE` | `CoreStats: 0`, `LogStats: 0` | 框架内置扩展 |
| `DOWNLOADER_STATS` | `True` | 是否启用 `DownloaderStats` 统计请求/响应字节数与状态码分布 |
| `LOGSTATS_INTERVAL` | `60.0` | `LogStats` 打印抓取速率（pages/min、items/min）的时间间隔（秒），设为 `0` 关闭 |
| `STATS_CLASS` | `"aiofox.libs.statscollectors.MemoryStatsCollector"` | 统计数据收集器类 |
| `STATS_DUMP` | `True` | 爬虫关闭时是否在日志中打印完整统计字典 |

### 2.9 依赖注入注册表（高级）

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

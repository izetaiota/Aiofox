# 核心组件指南（下载器、调度器、中间件、管道、扩展与信号）

本文档详细介绍 Aiofox 各可扩展核心组件的接口规范、内置实现与自定义开发方式。

---

## 1. HTTP 下载器后端（Download Handlers）

Aiofox 内置 5 种下载器后端，均位于 `aiofox/core/downloader/handlers/`，通过 `settings.py` 中的 `DOWNLOAD_HANDLER`（或环境变量 `AIOFOX_DOWNLOAD_HANDLER`）指定。

### 1.1 后端对比

| 后端类路径 | 底层库 | 执行模型 | 代理支持 (`request.meta["proxy"]`) | TLS 指纹 (`TLS_CIPHERS`) | 适用场景 |
|---|---|---|---|---|---|
| `aiofox.core.downloader.handlers.httpx.HttpxDownloadHandler`（默认） | `httpx` | 原生异步 | 字符串（`proxy=`）或字典（`mounts=`） | 随机加密套件 | 通用场景、支持 HTTP/2（需装 `aiofox[httpx]`） |
| `aiofox.core.downloader.handlers.aiohttp.AioHttpDownloadHandler` | `aiohttp` | 原生异步 | 字符串 | 随机加密套件 | 高并发纯 HTTP 抓取、支持持久 Session（`REQUESTS_SESSION_STATS=True`） |
| `aiofox.core.downloader.handlers.requests.RequestsDownloadHandler` | `requests` | `asyncio.to_thread` 线程池 | 字符串（自动填充 `http`/`https`） | 调整 urllib3 默认套件 | 兼容依赖 `requests` 生态的场景 |
| `aiofox.core.downloader.handlers.curl_cffi.CurlCffiDownloadHandler` | `curl_cffi` | 原生异步 `AsyncSession` | 字符串（自动填充 `http`/`https`） | 浏览器指纹模拟（`impersonate`） | 对抗 TLS/JA3 指纹检测（需装 `aiofox[curl_cffi]`） |
| `aiofox.core.downloader.handlers.pyhttpx.PyHttpxDownloadHandler` | `pyhttpx` | `asyncio.to_thread` 线程池 | 字符串（`https`） | 底层支持 HTTP/2 | 需要 `pyhttpx` 指纹的场景（需自行安装 `pyhttpx`） |

### 1.2 单请求级 `meta` 常用参数

- `request.meta["proxy"]`：为当前请求设置代理，如 `"http://127.0.0.1:7890"` 或 `"http://user:pass@host:port"`。
  - 在 `HttpxDownloadHandler` 中也支持字典格式（如 `{"http://": "http://...", "https://": "http://..."}`），会自动转换为 `httpx.AsyncHTTPTransport` 挂载到 `mounts`。
- `request.meta["TLS_CIPHERS"]`：布尔值，为 `True` 时仅为当前请求启用随机 TLS 加密套件（或在 `CurlCffiDownloadHandler` 中随机选择内置浏览器 `impersonate` 指纹）。
- `request.meta["allow_redirects"]`：在 `RequestsDownloadHandler` 中控制是否允许重定向（默认 `True`）。
- `request.meta["playwright"]`：为 `True` 时该请求改走 Playwright 浏览器渲染（见 [1.3 节](#13-playwright-浏览器处理器按请求自动路由)）。
- `request.meta["playwright_block_resources"]`：覆盖浏览器模式下拦截的资源类型（`False` 不拦截，列表指定类型），仅对浏览器请求生效。
- `request.meta["playwright_wait_until"]` / `request.meta["playwright_wait_for"]`：浏览器请求的导航停止条件（`load` / `domcontentloaded` / `networkidle` / `commit`）与需要等待出现的 CSS 选择器，用于在 `load` 之后才渲染完成的页面。
- `request.meta["session_id"]`：为 `True`/字符串时把浏览器请求绑定到独立的浏览器上下文（独立 Cookie 与存储），仅对浏览器请求生效。
- `request.meta["download_slot"]`：自定义下载 Slot 的分组键（默认按主机名划分），让不同主机共用同一个并发 / 延迟额度。
- `request.meta["dont_retry"]`：为 `True` 时关闭内置重试；`retry_times` 由 `RetryMiddleware` 维护，记录当前请求已重试的次数。

### 1.3 Playwright 浏览器处理器（按请求自动路由）

除上表 5 种 HTTP 后端外，`aiofox.core.downloader.handlers.playwright.PlaywrightDownloadHandler` 负责 JS 渲染页面。它**不通过 `DOWNLOAD_HANDLER` 选择**：`Downloader` 在发送每个请求前检查 `meta["playwright"]`，为真时路由到浏览器处理器，否则交给 HTTP 后端。浏览器处理器与其浏览器池在第一个浏览器请求出现时才创建，未使用时没有任何开销。完整说明见 [Playwright 浏览器渲染](./playwright.md)。

---

## 2. 调度器与分布式队列

### 2.1 内存调度器（默认）

```python
SCHEDULER = "aiofox.core.scheduler.memory.MemoryScheduler"
```

底层使用 `aiofox.queue.memory._queue.PriorityQueue`（基于 `asyncio.Queue` + `pickle` 序列化），适用于单机运行、无需外部中间件。

### 2.2 Redis 分布式调度器

```python
SCHEDULER = "aiofox.core.scheduler.redis.RedisScheduler"
REDIS_URI = "redis://:password@127.0.0.1:6379/1"
# 或使用字典形式：
# REDIS_TCP = {"host": "127.0.0.1", "port": 6379, "password": "password", "db": 1}
QUEUE_KEY = "%(spider)s:requests"
SPIDER_IDLE = True  # 可选：队列空时不退出，持续监听新任务
```

**工作原理**：
- 底层使用 `aiofox.queue.redis._queue_async.aio_priority_queue`（基于 `redis.asyncio` 的 `BlockingConnectionPool`）。
- 请求先通过 `aiofox.queue.convert.request_to_dict()` 转为可序列化字典（`callback` / `errback` 自动保存为 Spider 方法名），再用 `json` 序列化写入 Redis Sorted Set（`ZADD`），分值为 `-priority`（优先级越高越先出队）。
- 出队通过事务管线原子执行 `ZRANGE` + `ZREMRANGEBYRANK`，并反序列化还原为 `Request` 对象。
- **多机分布式部署**：在多台机器运行同一 `Spider` 并配置相同的 `REDIS_URI` 和 `QUEUE_KEY`，即可共同消费同一队列。

### 2.3 RabbitMQ 独立队列模块

`aiofox.queue.rabbitmq` 提供了基于 `pika` 的优先级队列封装（需安装 `aiofox[rabbitmq]`），可供外部任务投递器或自定义调度器直接调用：

```python
from aiofox.queue.rabbitmq import priority_queue

queue = priority_queue(
    key="message:queue",
    mq={"host": "127.0.0.1", "port": 5672, "username": "admin", "password": "admin", "max_priority": 100},
)
queue.push({"url": "https://example.com", "priority": 10})
method, msg = queue.pop()
if method:
    queue.finish(method)
```

### 2.4 请求去重过滤（DupeFilter）

`MemoryScheduler` 与 `RedisScheduler` 在入队前都会调用 `DUPEFILTER_CLASS` 指定的去重过滤器（默认 `aiofox.dupefilters.MemoryDupeFilter`）：

- **指纹算法**：`request_fingerprint()` 对「HTTP 方法 + 规范化 URL（查询参数排序、去掉 fragment）+ 请求体（`json` / `body`）」计算 SHA1，请求头、Cookie 与 `meta` 不参与。
- **跳过去重**：`Request.dont_filter = True` 的请求直接入队；内置 `RetryMiddleware` 产生的重试请求自动带该标记。
- **被过滤的请求**：`enqueue_request()` 返回 `False`，引擎发送 `request_dropped` 信号，统计项 `dupefilter/filtered` 加 1，并按 `DUPEFILTER_DEBUG` / `DUPEFILTER_LOGCOUNT` 输出 DEBUG 日志。
- **关闭去重**：`DUPEFILTER_CLASS = None`。
- **自定义过滤器**：继承 `aiofox.dupefilters.BaseDupeFilter` 并实现 `request_seen(request) -> bool`（返回 `True` 表示重复），可选实现 `open()` / `close(reason)` / `log(request, spider)`。

> 指纹集合保存在过滤器实例所在的进程内：使用 `RedisScheduler` 多机部署时，各进程只知道自己调度过的请求（跨进程共享的 `RedisDupeFilter` 属于后续路线图）。

---

## 3. 下载器中间件（Downloader Middlewares）

下载器中间件位于 Engine/Downloader 与实际网络请求之间，由 `DownloaderMiddlewareManager` 管理，**同时支持同步 (`def`) 与异步 (`async def`) 方法**。

### 3.1 执行顺序与返回值约定

- `process_request(self, request, spider)`：**按权重从小到大**执行。
  - 返回 `None`：继续执行后续中间件并最终发起下载。
  - 返回 `Response`：停止后续 `process_request` 与网络下载，直接进入 `process_response` 链。
  - 返回 `Request`：停止后续 `process_request`，用新请求发起下载（或在中间件链短路）。
  - 抛出异常（含 `IgnoreRequest`）：进入 `process_exception` 链。
- `process_response(self, request, response, spider)`：**按权重从大到小**执行。
  - 返回 `Response`：继续传递给前一个中间件，最终送往 `Scraper`。
  - 返回 `Request`：停止后续 `process_response`，将请求重新送回调度器。**调度器会对其做去重**：重新调度一个已抓取过的请求必须设置 `dont_filter = True`。中间件一旦返回 `Request`，Spider 上的 `process_response` 钩子不会再被调用。
- `process_exception(self, request, exception, spider)`：**按权重从大到小**执行。
  - 返回 `None`：继续调用下一个 `process_exception`。
  - 返回 `Response` 或 `Request`：中止异常传递链，转由引擎按响应或重新调度处理；此时 Spider 上的 `process_exception` 钩子不会再被调用。
  - 全部中间件都未处理时，异常继续交给 Spider 的 `process_exception` 钩子（若定义），否则作为下载失败记录日志。

> 浏览器请求（`meta["playwright"] = True`）与 HTTP 请求走**同一条**下载中间件链：重试、统计、自适应并发对两者同样生效。

### 3.2 自定义中间件示例

```python
from aiofox import signals


class CustomHeaderMiddleware:
    @classmethod
    def from_crawler(cls, crawler):
        mw = cls()
        crawler.signals.connect(mw.spider_opened, signal=signals.spider_opened)
        return mw

    async def process_request(self, request, spider):
        request.headers["X-Custom-Source"] = spider.name
        return None

    def spider_opened(self, spider):
        spider.logger.info("CustomHeaderMiddleware ready for %s" % spider.name)
```

在 `settings.py` 中注册：

```python
DOWNLOADER_MIDDLEWARES = {
    "myproject.middlewares.CustomHeaderMiddleware": 543,
    # 如需禁用某个内置中间件，设为 None：
    # "aiofox.middleware.adaptive_concurrency.AdaptiveConcurrencyMiddleware": None,
}
```

需要在中间件里自行重新调度请求时（例如把请求改写后重新入队），记得设置 `dont_filter`，否则会被去重过滤器丢弃：

```python
async def process_response(self, request, response, spider):
    if response.status == 403:  # 429 / 5xx / 超时已由内置 RetryMiddleware 处理
        retry = request.copy()
        retry.dont_filter = True
        retry.meta["retry_times"] = request.meta.get("retry_times", 0) + 1
        return retry
    return response
```

### 3.3 内置下载器中间件

1. **`AdaptiveConcurrencyMiddleware`（权重 500）**：当 `ADAPTIVE_CONCURRENCY_ENABLED = True` 时，记录请求耗时滑动窗口，周期性按 `target_response_time / avg_response_time` 在 `[MIN, MAX]` 之间计算并发数，并通过 `Downloader.set_total_concurrency()` 直接作用于运行中的下载器（全局上限与各 Slot 并发同时调整，不修改已冻结的 `Settings`）。
2. **`RetryMiddleware`（权重 550，`aiofox.libs.downloadermiddlewares.retry`）**：响应状态码在 `RETRY_HTTP_CODES` 内，或下载抛出超时 / 连接类异常时，按指数退避（`RETRY_BACKOFF_BASE × 2^(n-1)`，上限 `RETRY_BACKOFF_MAX`）重试，最多 `RETRY_TIMES` 次；429 / 503 响应会遵循 `Retry-After`（不超过 `RETRY_MAX_AFTER`）。统计项：`retry/count`、`retry/max_reached`、`retry/status_code_count/<code>`、`retry/exception_type_count/<module.Exception>`。受 `RETRY_ENABLED` 控制。
3. **`DownloaderStats`（权重 850）**：受 `DOWNLOADER_STATS` 控制，统计请求数、各 HTTP 方法计数、请求/响应字节数及各状态码数量。

---

## 4. 数据处理管道（Item Pipelines）

当 Spider 回调 `yield` 一个 `dict`（Item）时，`Scraper` 会依次调用 `ITEM_PIPELINES`（按权重从小到大），同样支持同步或异步方法。

```python
from aiofox.exceptions import DropItem


class CleanAndSavePipeline:
    async def open_spider(self, spider):
        spider.logger.info("Pipeline opened")

    async def process_item(self, item, spider):
        if not item.get("text"):
            raise DropItem("Empty text field")
        item["text"] = item["text"].strip()
        return item

    async def close_spider(self, spider):
        spider.logger.info("Pipeline closed")
```

在 `settings.py` 中启用：

```python
ITEM_PIPELINES = {
    "myproject.pipelines.CleanAndSavePipeline": 300,
}
```

Pipeline 的处理结果：

- 正常返回 `item`：继续交给下一个 Pipeline，全部通过后触发 `item_scraped`，并交给 `FeedExporter` 导出（见 [5.1 节](#51-内置扩展)）。
- 抛出 `DropItem`：记录 DEBUG 日志并触发 `item_dropped`，**不会**被导出。
- 抛出其他异常：触发 `item_error`，该 Item 同样不会被导出，爬虫继续运行。

### 4.1 `Item` 数据模型与字段校验

Spider 也可以 `yield` 一个 `aiofox.item.Item` 子类的实例，用来声明字段、类型与默认值：

```python
from aiofox.item import Field, Item


class QuoteItem(Item):
    text = Field(py_type=str, required=True)
    author = Field(py_type=str, default="anonymous")
    tags = Field(py_type=list, default=list)
```

- 未声明的键无法赋值（`KeyError`），与 `py_type` 不匹配的非 `None` 值会被拒绝（`TypeError`）；`default` 为可调用对象时每个 Item 各调用一次，否则深拷贝一份。
- `item.validate()` 检查必填字段（`required=True`）是否为 `None`、字段类型是否匹配、是否混入未声明的键，有问题时抛出 `aiofox.exceptions.ItemValidationError`。
- `ItemPipelineManager` 在调用第一个 Pipeline 之前会对带 `validate()` 方法的 Item 自动执行校验，校验失败的 Item 按 Pipeline 异常处理（触发 `item_error`，不导出），无需在每个 Pipeline 里重复校验。普通 `dict` 不受影响。

---

## 5. 扩展（Extensions）与信号系统（Signals）

### 5.1 内置扩展

- **`CoreStats`**（`aiofox.libs.extensions.corestats.CoreStats`）：监听 `spider_opened` / `spider_closed` / `item_scraped` / `item_dropped` / `response_received`，自动记录 UTC 起止时间（`datetime.now(timezone.utc)`）、耗时、抓取数、丢弃原因分布等统计。
- **`LogStats`**（`aiofox.libs.extensions.logstats.LogStats`）：每隔 `LOGSTATS_INTERVAL` 秒输出一次当前爬取速率（pages/min 与 items/min）。
- **`FeedExporter`**（`aiofox.libs.extensions.feedexport.FeedExporter`）：监听 `item_scraped`，把通过 Pipeline 的 Item 写入 `FEEDS` 配置的导出目标（JSON Lines / CSV，本地文件或标准输出）。CLI 的 `-o` / `-O` / `-t` 会写入同一配置；每个成功写入的 Item 计入统计项 `feedexport/success_count/<uri>`。受 `FEED_ENABLED` 控制，配置项见[配置手册 §2.12](./settings.md)。

### 5.2 全局信号一览（`aiofox/signals.py`）

通过 `crawler.signals.connect(handler, signal=signals.<name>)` 订阅，支持同步和异步处理器：

| 信号常量 | 触发时机 |
|---|---|
| `engine_started` | 引擎启动时 |
| `engine_stopped` | 引擎停止时 |
| `spider_opened` | Spider 打开完成时（携带 `spider`） |
| `spider_idle` | 引擎检测到 Spider 空闲时（可抛 `DontCloseSpider` 阻止关闭） |
| `spider_closed` | Spider 关闭时（携带 `spider`, `reason`） |
| `spider_error` | Spider 回调抛出未捕获异常时（携带 `failure`, `response`, `spider`） |
| `request_scheduled` | 请求入队时 |
| `request_dropped` | 请求被丢弃时（如被去重过滤器判定为重复，携带 `request`, `spider`） |
| `request_reached_downloader` | 请求进入下载器时 |
| `request_left_downloader` | 请求离开下载器时 |
| `response_received` | 收到响应进入引擎时（携带 `response`, `request`, `spider`） |
| `response_downloaded` | 响应下载完成时 |
| `item_scraped` | Item 成功通过 Pipeline 时（携带 `item`, `response`, `spider`） |
| `item_dropped` | Item 被 `DropItem` 丢弃时（携带 `item`, `response`, `spider`, `exception`） |
| `item_error` | Item 在 Pipeline 发生非 `DropItem` 异常时（携带 `item`, `response`, `spider`, `failure`） |

---

## 6. 核心异常体系（`aiofox/exceptions.py`）

| 异常 / 警告类 | 用途 |
|---|---|
| `DownloadError` | 下载过程通用异常基类 |
| `TimeoutError`（继承 `DownloadError`） | 请求超时异常（如 `HttpxDownloadHandler` 捕获 `httpx.TimeoutException` 后抛出） |
| `ConnectionError`（继承 `DownloadError`） | 网络连接失败异常（如 `HttpxDownloadHandler` 捕获 `httpx.RequestError` 后抛出） |
| `StopDownload(fail=True)` | 主动中止响应体下载 |
| `IgnoreRequest` | 中间件主动忽略请求，不计为下载错误日志 |
| `DropItem` | Pipeline 主动丢弃某个 Item |
| `ItemValidationError` | `Item.validate()` 发现必填字段缺失时抛出 |
| `DontCloseSpider` | 在 `spider_idle` 信号处理函数中抛出，阻止引擎自动关闭爬虫 |
| `CloseSpider(reason='cancelled')` | 在 Spider 回调中抛出以主动结束当前爬虫 |
| `NotConfigured` | 组件/扩展在 `from_crawler` 中抛出表示当前配置下不启用自身 |
| `NotSupported` | 调用当前对象不支持的特性时抛出 |
| `UsageError` | CLI 命令行用法错误 |
| `ContractFail` | 契约断言失败 |
| `AiofoxDeprecationWarning` | 框架内部废弃特性警告 |

---

## 7. 日志系统与自定义输出（`aiofox/utils/log.py`）

Aiofox 使用 `loguru` 作为底层日志引擎，并封装了 `LogFormatter`：

- **级别图标自动适配**：
  - 默认开启 `LOG_ICON = True`，并在初始化时自动检测 `sys.stdout.encoding` 是否支持渲染 Unicode 图标；若终端编码不支持（如部分 GBK 控制台）会自动降级为无图标格式，避免编码异常。
  - 在 Windows 环境下，`_normalize_level_icon()` 会自动为窄基字符的 VS16 图标（如 `⚠️`）补齐空格，避免终端字符重叠。
  - 文件日志默认 `LOG_FILE_ICON = False`，保持纯文本日志便于检索与采集。
- **内置日志格式**：
  - `LogFormatter.simple_formatter`：默认控制台精简彩色格式（时间 + 模块名 + 级别 + 消息）
  - `LogFormatter.default_formatter`：包含主机 IP、`log_name`、行号等完整调试字段
  - `LogFormatter.kafka_formatter`：面向日志采集管线的管道分隔纯文本格式（含进程号、线程号）
- **自定义日志接收回调**：可通过 `LogFormatter.setter_log_handler(logger, callback)` 将日志实时推送到外部回调（如 Kafka、告警系统等）：

```python
from aiofox.utils.log import LogFormatter, logger

def my_sink(message):
    # 处理格式化后的日志字符串
    ...

LogFormatter.setter_log_handler(logger, callback=my_sink)
```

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
  - 返回 `Request`：停止后续 `process_response`，将请求重新送回调度器。
- `process_exception(self, request, exception, spider)`：**按权重从大到小**执行。
  - 返回 `None`：继续调用下一个 `process_exception`。
  - 返回 `Response` 或 `Request`：中止异常传递链，转由引擎按响应或重新调度处理。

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

    async def process_response(self, request, response, spider):
        if response.status == 429:
            return request.copy()
        return response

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

### 3.3 内置下载器中间件

1. **`AdaptiveConcurrencyMiddleware`（权重 500）**：当 `ADAPTIVE_CONCURRENCY_ENABLED = True` 时，记录请求耗时滑动窗口，周期性按 `target_response_time / avg_response_time` 在 `[MIN, MAX]` 之间动态更新 `CONCURRENT_REQUESTS`。
2. **`DownloaderStats`（权重 850）**：受 `DOWNLOADER_STATS` 控制，统计请求数、各 HTTP 方法计数、请求/响应字节数及各状态码数量。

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

---

## 5. 扩展（Extensions）与信号系统（Signals）

### 5.1 内置扩展

- **`CoreStats`**（`aiofox.libs.extensions.corestats.CoreStats`）：监听 `spider_opened` / `spider_closed` / `item_scraped` / `item_dropped` / `response_received`，自动记录 UTC 起止时间（`datetime.now(timezone.utc)`）、耗时、抓取数、丢弃原因分布等统计。
- **`LogStats`**（`aiofox.libs.extensions.logstats.LogStats`）：每隔 `LOGSTATS_INTERVAL` 秒输出一次当前爬取速率（pages/min 与 items/min）。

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
| `request_dropped` | 请求被丢弃时 |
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

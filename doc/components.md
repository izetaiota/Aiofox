# 核心组件指南（下载器、调度器、中间件、管道、扩展与信号）

本文档详细介绍 Aiofox 各可扩展核心组件的接口规范、内置实现与自定义开发方式。

---

## 1. HTTP 下载器后端（Download Handlers）

Aiofox 内置 5 种下载器后端，均位于 `aiofox/core/downloader/handlers/`，通过 `settings.py` 中的 `DOWNLOAD_HANDLER`（或环境变量 `AIOFOX_DOWNLOAD_HANDLER`）指定。

### 1.1 后端对比

| 后端类路径 | 底层库 | 执行模型 | 代理支持 (`request.meta["proxy"]`) | TLS 指纹 (`TLS_CIPHERS`) | 适用场景 |
|---|---|---|---|---|---|
| `aiofox.core.downloader.handlers.httpx.HttpxDownloadHandler`（默认） | `httpx` | 原生异步 | 字符串（`proxy=`）或字典（`mounts=`）；每个代理一组客户端；`socks5` / `socks5h` 需装 `aiofox[socks]` | 随机加密套件（4 组轮换） | 通用场景、支持 HTTP/2（需装 `aiofox[httpx]`） |
| `aiofox.core.downloader.handlers.aiohttp.AioHttpDownloadHandler` | `aiohttp` | 原生异步 | HTTP 代理为字符串，随请求传递；`socks5` / `socks5h` 需装 `aiofox[socks]`，每个 SOCKS 代理一组会话 | 随机加密套件（4 组轮换） | 高并发纯 HTTP 抓取 |
| `aiofox.core.downloader.handlers.requests.RequestsDownloadHandler` | `requests` | `asyncio.to_thread` 线程池 | 字符串（自动填充 `http`/`https`）；`socks5` / `socks5h` 需装 `aiofox[socks]` | 调整 urllib3 默认套件 | 兼容依赖 `requests` 生态的场景 |
| `aiofox.core.downloader.handlers.curl_cffi.CurlCffiDownloadHandler` | `curl_cffi` | 原生异步 `AsyncSession` | 字符串（自动填充 `http`/`https`），含 `socks5` / `socks5h` | 浏览器指纹模拟（`CURL_IMPERSONATE` / `meta["impersonate"]`，未设置时由 `TLS_CIPHERS` 决定；模仿时请求带该浏览器自己的 `User-Agent` 和 `sec-ch-ua*`） | 对抗 TLS/JA3 指纹检测（需装 `aiofox[curl_cffi]`） |
| `aiofox.core.downloader.handlers.pyhttpx.PyHttpxDownloadHandler` | `pyhttpx` | `asyncio.to_thread` 线程池 | 字符串（`https`） | 底层支持 HTTP/2 | 需要 `pyhttpx` 指纹的场景（需自行安装 `pyhttpx`） |

### 1.2 连接复用、Cookie 与证书校验

httpx、aiohttp、requests、curl_cffi 四个处理器默认**复用连接**：httpx、aiohttp 与 requests 把客户端（会话）留给之后的请求继续用，curl_cffi 保留一个 `AsyncSession`，都到爬虫结束时才关闭。客户端里只放连接级的选项（证书校验、代理）；请求头、请求体、Cookie、超时、重定向仍然按请求传递。`pyhttpx` 处理器仍是每个请求新建连接。

- **`DOWNLOAD_KEEP_ALIVE = False`**：每个请求新建客户端，用完即关（0.2.0 的行为）。
- **并发**：httpx / aiohttp / requests 的客户端一次只借给一个请求，同时在途的请求各占一个，空闲的留给之后的请求（httpx / aiohttp 每个代理、每种加密套件最多留 4 个，requests 最多留 4 个 `Session`，多出来的用完即关）。requests 处理器的请求在线程池里发出，一个接一个的请求可能落在不同的线程上，`Session` 不属于某个线程，所以它们仍然共用一条连接。
- **代理**：httpx 只能在创建客户端时指定代理，所以每个在用的代理各有一组客户端，最多记 64 个代理（超出时最久没用的让出）；aiohttp 的 HTTP 代理随请求传递，SOCKS 代理属于会话（在连接器里），每个 SOCKS 代理各有一组会话；requests 与 curl_cffi 的代理都随请求传递。各处理器支持的代理协议见[代理池与反爬检测 §1.6](./anti-block.md#16-各处理器支持的代理协议)。
- **`TLS_CIPHERS`**：连接和它建立时用的加密套件绑定，所以 httpx / aiohttp 处理器开启后按 4 个加密套件各留一组客户端，请求随机选一组（0.2.0 是每个请求随机一次）。requests 处理器改的是 urllib3 的默认套件，之后新建的连接使用；curl_cffi 处理器每个请求随机选一个浏览器指纹。
- **Cookie**：请求结束后客户端的 Cookie 罐就被清空，响应的 `Set-Cookie` 不会带到下一个请求。请求自带的 `cookies` 随请求发出；HTTP 库自己跟随重定向时，重定向途中设置的 Cookie 只在这一个请求的重定向链里有效。想让 Cookie 跨请求保留，开启 `CookiesMiddleware`（`COOKIES_ENABLED = True`）。
- **重定向**：默认（`REDIRECT_ENABLED = False`）由 HTTP 库自己跟随重定向。开启 `RedirectMiddleware` 后由引擎跟随，每个中间件都能看到 30x 响应本身。
- **证书校验**：`DOWNLOAD_TLS_VERIFY = True`（默认）时四个处理器都校验 HTTPS 证书。抓取自签名或证书链不完整的站点时设为 `False`，日志会提示一次。该设置对浏览器请求不生效。

### 1.3 单请求级 `meta` 常用参数

- `request.meta["proxy"]`：为当前请求设置代理，如 `"http://127.0.0.1:7890"` 或 `"http://user:pass@host:port"`。
  - 在 `HttpxDownloadHandler` 中也支持字典格式（如 `{"http://": "http://...", "https://": "http://..."}`），会自动转换为 `httpx.AsyncHTTPTransport` 挂载到 `mounts`。
- `request.meta["TLS_CIPHERS"]`：布尔值，为 `True` 时仅为当前请求启用随机 TLS 加密套件（或在 `CurlCffiDownloadHandler` 中随机选择内置浏览器 `impersonate` 指纹）。
- `request.meta["dont_use_proxy"]`：为 `True` 时代理池中间件不给这个请求分配代理；`request.meta["proxy_pool"]` 与 `request.meta["proxy_failed"]` 由代理池中间件维护（前者表示代理来自池子，后者是这次请求已失败的代理），见[代理池与反爬检测 §1.5](./anti-block.md#15-在爬虫里控制)。
- `request.meta["dont_detect_ban"]`：为 `True` 时反爬检测中间件不检查这个请求的响应；`request.meta["ban_reason"]` 与 `request.meta["ban_diverted"]` 由它写在重新请求的请求上（被拒绝的原因、已重新请求的次数），见[反爬检测](./anti-block.md#2-反爬检测)。
- `request.meta["impersonate"]`：只对 `CurlCffiDownloadHandler` 生效，指定这个请求模仿的浏览器（如 `"chrome124"`），优先于 `CURL_IMPERSONATE`；`False` 表示不模仿。模仿浏览器的请求带该浏览器自己的 `User-Agent` 和 `sec-ch-ua*`（`CURL_IMPERSONATE_USER_AGENT`，默认开启）。
- `request.meta["impersonate_user_agent"]`：布尔值，只对这个请求改上一条：`False` 发请求自己的 `User-Agent`，`True` 在 `CURL_IMPERSONATE_USER_AGENT = False` 时也让它跟随浏览器，见[代理池与反爬检测 §3.1](./anti-block.md#31-ua-与-tls-指纹联动)。
- `request.meta["allow_redirects"]`：HTTP 处理器是否自己跟随重定向（默认 `True`）。`RedirectMiddleware` 开启时会给每个请求设为 `False`，改由引擎跟随重定向；带 `meta["dont_redirect"] = True` 的请求保持 `True`，交给 HTTP 库（见 1.2 节）。
- `request.meta["playwright"]`：为 `True` 时该请求改走 Playwright 浏览器渲染（见 [1.4 节](#14-playwright-浏览器处理器按请求自动路由)）。
- `request.meta["playwright_block_resources"]`：覆盖浏览器模式下拦截的资源类型（`False` 不拦截，列表指定类型），仅对浏览器请求生效。
- `request.meta["playwright_wait_until"]` / `request.meta["playwright_wait_for"]`：浏览器请求的导航停止条件（`load` / `domcontentloaded` / `networkidle` / `commit`）与需要等待出现的 CSS 选择器，用于在 `load` 之后才渲染完成的页面。
- `request.meta["session_id"]`：为 `True`/字符串时把浏览器请求绑定到独立的浏览器上下文（独立 Cookie 与存储），仅对浏览器请求生效。
- `request.meta["download_slot"]`：自定义下载 Slot 的分组键（默认按主机名划分），让不同主机共用同一个并发 / 延迟额度。一个键空闲时下载器会回收它的槽位，下一个请求来时按同一个键新建；新建的槽位接着用这个键上一次的间隔（运行中改过的 `delay` 不会因此复原），见[自动限速](./middlewares.md#10-自动限速autothrottle)。
- `request.meta["dont_retry"]`：为 `True` 时关闭内置重试；`retry_times` 由 `RetryMiddleware` 维护，记录当前请求已重试的次数。

此外，内置中间件还识别一批按请求的 `meta` 键：`dont_redirect`（不跟随重定向）、`cookiejar` / `dont_merge_cookies`（Cookie 罐与一次性请求）、`dont_cache` / `cache_key`（HTTP 缓存）、`dont_snapshot`（不保存快照）等，见[内置中间件与缓存](./middlewares.md)。

### 1.4 Playwright 浏览器处理器（按请求自动路由）

除上表 5 种 HTTP 后端外，`aiofox.core.downloader.handlers.playwright.PlaywrightDownloadHandler` 负责 JS 渲染页面。它**不通过 `DOWNLOAD_HANDLER` 选择**：`Downloader` 在发送每个请求前检查 `meta["playwright"]`，为真时路由到浏览器处理器，否则交给 HTTP 后端。浏览器处理器与其浏览器池在第一个浏览器请求出现时才创建，未使用时没有任何开销。完整说明见 [Playwright 浏览器渲染](./playwright.md)。

---

## 2. 调度器与分布式队列

### 2.1 内存调度器（默认）

```python
SCHEDULER = "aiofox.core.scheduler.memory.MemoryScheduler"
```

底层使用 `aiofox.queue.memory._queue.PriorityQueue`（基于 `asyncio.Queue` + `pickle` 序列化），适用于单机运行、无需外部中间件。

设置 `JOBDIR` 后支持**单机续爬**：队列里未下载的请求、在途请求与去重指纹，每 `JOBDIR_SAVE_INTERVAL`（默认 30 秒）及爬虫关闭时由 `aiofox.libs.job.JobDir` 写入该目录（先写临时文件再原子替换，`crawl_state.pickle`）。下次用同一个 `JOBDIR` 启动时恢复队列与指纹并跳过 `start_requests()`（日志 `Resuming crawl from …`）；正常跑完（`finish_reason == "finished"`）状态文件被清除，`shutdown`（Ctrl+C / SIGTERM）或进程被杀则保留。回调不是爬虫方法的请求无法保存（日志 `Cannot save request …`）。完整说明见[断点续爬与 Redis](./persistence.md)。

### 2.2 Redis 分布式调度器

```python
SCHEDULER = "aiofox.core.scheduler.redis.RedisScheduler"
DUPEFILTER_CLASS = "aiofox.dupefilters.RedisDupeFilter"   # 多 worker 共享去重（见 2.4）
REDIS_URI = "redis://:password@127.0.0.1:6379/1"
# 或使用字典形式：
# REDIS_TCP = {"host": "127.0.0.1", "port": 6379, "password": "password", "db": 1}
QUEUE_KEY = "%(spider)s:requests"
SPIDER_IDLE = True  # 可选：队列空时不退出，持续监听新任务
```

**工作原理**：
- 底层使用 `aiofox.queue.redis._queue_async.aio_priority_queue`（基于 `redis.asyncio` 的 `BlockingConnectionPool`）。
- 请求先通过 `aiofox.queue.convert.request_to_dict()` 转为可序列化字典（`callback` / `errback` 自动保存为 Spider 方法名），再用 `json` 序列化写入 Redis Sorted Set（`ZADD`），分值为 `-priority`（优先级越高越先出队）。
- **取出与确认**：`pop` 由一段 Lua 脚本原子完成「`ZRANGE` + `ZREMRANGEBYRANK` 出队 + 写入该 worker 的在途集合 + 刷新心跳」；请求被爬虫处理完后，引擎调用 `release(request)` → 队列的 `finish(request)` 从在途集合删除（确认）。Redis 里有四类键：`QUEUE_KEY`（队列）、`<QUEUE_KEY>:workers`（各 worker 心跳）、`<QUEUE_KEY>:inflight:<worker_id>`（各 worker 在途请求）、`<QUEUE_KEY>:starts`（这一轮抓取已入队的起始请求）。
- **在途回收**：worker 超过 `REDIS_WORKER_TTL`（默认 30 秒）没有心跳即视为死亡，它在途的请求由任意存活 worker 立即放回队列；存活 worker 的请求在途超过 `REDIS_INFLIGHT_TIMEOUT`（默认 600 秒，`0` 关闭）也被放回。引擎每次心跳都触发一次回收检查（至多每 10 秒做一次），判断爬虫是否结束（队列取空）时再强制做一次；回收失败（Redis 暂不可用）只记警告，不中断抓取。
- **退出时机**：自己的任务做完但其它存活 worker 仍有在途请求时，worker 不会退出（`has_pending_requests()` 把它们算作待处理——那些请求可能产出新任务）。正常关闭时 worker 先从 workers 集合注销，再把本机在途请求放回队列。
- **多机分布式部署**：在多台机器运行同一 `Spider` 并配置相同的 `REDIS_URI` 和 `QUEUE_KEY`，即可共同消费同一队列；队列键与指纹键都带 `%(spider)s`，换爬虫名等于换队列。每个 worker 都会执行 `start_requests()`，起始请求一轮只入队一次：第一个取到它的 worker 入队，其余的跳过（统计项 `scheduler/start_requests/skipped`），见[断点续爬与 Redis](./persistence.md)第 3 节。

完整说明见[断点续爬与 Redis](./persistence.md)。

**分片调度器 `ShardedRedisScheduler`**（`aiofox.core.scheduler.redis`，`RedisScheduler` 的子类）：把一次抓取分成 `SHARD_COUNT` 片，Redis 里每片一个队列（`<QUEUE_KEY>:<分片>`），每个节点用 `SHARD_ID` 指定自己负责的一片，只从这一片取。入队时 `queue_for(request)` 算出请求的分片并推进那一片的队列——这是 `Scheduler` 基类上的钩子（默认返回本队列），分片调度器用 `aiofox.queue.shards.shard_of()` 实现：按 `SHARD_BY`（`"domain"` 是下载槽位的键，`"request"` 是请求指纹）取稳定哈希，每个节点算得一样。去重过滤器仍是共用的一份（分片时要配 `RedisDupeFilter`）；回收检查对每一片都做，挂掉节点的在途请求回到它自己那一片。节点结束的条件：自己的队列空了，且其它每一片要么没有存活节点（`PriorityQueue.live_workers_size()`），要么没有排队和在途的请求。完整说明见[分布式分片与节点状态](./distributed.md)。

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
- **跳过去重**：`Request.dont_filter = True` 的请求直接入队；内置 `RetryMiddleware` 产生的重试请求自动带该标记，起始请求也是（下一轮抓取还要从起始页出发）——几个 worker 共用 Redis 队列时，起始请求由调度器保证一轮只入队一次（见 2.2 节的 `RedisScheduler`）。
- **被过滤的请求**：`enqueue_request()` 返回 `False`，引擎发送 `request_dropped` 信号，统计项 `dupefilter/filtered` 加 1，并按 `DUPEFILTER_DEBUG` / `DUPEFILTER_LOGCOUNT` 输出 DEBUG 日志。
- **关闭去重**：`DUPEFILTER_CLASS = None`。
- **自定义过滤器**：继承 `aiofox.dupefilters.BaseDupeFilter` 并实现 `request_seen(request) -> bool`（返回 `True` 表示重复），可选实现 `open()` / `close(reason)` / `log(request, spider)`。

**`RedisDupeFilter`**（`aiofox.dupefilters.RedisDupeFilter`）：把指纹放在 Redis ZSET（`DUPEFILTER_KEY`，默认 `%(spider)s:dupefilter`）里，一条 `ZADD key fp now NX` 完成判重，所有配置相同的 worker 共享同一份指纹。`DUPEFILTER_TIMEOUT`（秒）给指纹加上首次出现后的过期时间，默认 `None` 永不过期。它的 `request_seen` / `open` / `close` 是协程方法，调度器会自动 await。使用 `RedisScheduler` 多机部署时应显式配置它——默认的 `MemoryDupeFilter` 各进程各管各的，同一个请求可能被不同 worker 各抓一次。

`MemoryDupeFilter` 的指纹集合支持被恢复：带 `JOBDIR` 续爬时，状态文件里的指纹经 `load_fingerprints()` 重新载入。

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

要在多个项目之间复用一组中间件、管道和它们的设置，把它们做成插件——一个独立的包，项目在 `PLUGINS` 里点名才生效，插件写的配置都压不过项目自己的。写法、`aiofox newplugin` 与 `aiofox plugins` 见[插件](./plugins.md)。

### 3.3 内置下载器中间件

1. **`AdaptiveConcurrencyMiddleware`（权重 500）**：当 `ADAPTIVE_CONCURRENCY_ENABLED = True` 时，记录请求耗时滑动窗口，周期性按 `target_response_time / avg_response_time` 在 `[MIN, MAX]` 之间计算并发数，并通过 `Downloader.set_total_concurrency()` 直接作用于运行中的下载器（全局上限与各 Slot 并发同时调整，不修改已冻结的 `Settings`）。
2. **`RetryMiddleware`（权重 550，`aiofox.libs.downloadermiddlewares.retry`）**：响应状态码在 `RETRY_HTTP_CODES` 内，或下载抛出超时 / 连接类异常时，按指数退避（`RETRY_BACKOFF_BASE × 2^(n-1)`，上限 `RETRY_BACKOFF_MAX`）重试，最多 `RETRY_TIMES` 次；429 / 503 响应会遵循 `Retry-After`（不超过 `RETRY_MAX_AFTER`）。统计项：`retry/count`、`retry/max_reached`、`retry/status_code_count/<code>`、`retry/exception_type_count/<module.Exception>`。受 `RETRY_ENABLED` 控制。
3. **`DownloaderStats`（权重 850）**：受 `DOWNLOADER_STATS` 控制，统计请求数、各 HTTP 方法计数、请求/响应字节数及各状态码数量。
4. **`MetricsMiddleware`（权重 845，`aiofox.libs.metrics.middleware`）**：按爬虫和域名记录尝试、响应、失败与耗时，以及 Item 的去向，写进进程级的 `crawler.metrics`；关闭它用 `METRICS_ENABLED = False`。见[运行指标与 Prometheus](./metrics.md)。

除以上四个始终开启的中间件外，`DOWNLOADER_MIDDLEWARES_BASE` 还登记了一批**按需开启**的内置中间件，各自的设置打开后才生效（未启用时不打警告、不占开销）：

| 中间件 | 权重 | 开关 |
|---|---|---|
| `HttpErrorMiddleware`（`aiofox.libs.downloadermiddlewares.httperror`） | 50 | `HTTPERROR_ENABLED` |
| `UserAgentMiddleware`（`aiofox.libs.downloadermiddlewares.useragent`） | 400 | `USER_AGENT` |
| `DefaultHeadersMiddleware`（`aiofox.libs.downloadermiddlewares.defaultheaders`） | 550 | `DEFAULT_HEADERS` |
| `RedirectMiddleware`（`aiofox.libs.downloadermiddlewares.redirect`） | 600 | `REDIRECT_ENABLED` |
| `CookiesMiddleware`（`aiofox.libs.downloadermiddlewares.cookies`） | 700 | `COOKIES_ENABLED` |
| `HttpCacheMiddleware`（`aiofox.libs.httpcache`） | 750 | `HTTPCACHE_ENABLED` |
| `ProxyPoolMiddleware`（`aiofox.libs.downloadermiddlewares.proxypool`） | 760 | `PROXY_POOL_ENABLED`（见[代理池](./anti-block.md#1-代理池)） |
| `HybridRoutingMiddleware`（`aiofox.libs.downloadermiddlewares.hybridrouting`） | 800 | `AUTO_BROWSER_ENABLED`（自动路由到浏览器） |
| `AutoThrottleMiddleware`（`aiofox.libs.downloadermiddlewares.autothrottle`） | 805 | `AUTOTHROTTLE_ENABLED`（按各域名的响应延迟调整请求间隔，见[自动限速](./middlewares.md#10-自动限速autothrottle)） |
| `BanDetectionMiddleware`（`aiofox.libs.downloadermiddlewares.bandetect`） | 810 | `BAN_DETECTION_ENABLED`（见[反爬检测](./anti-block.md#2-反爬检测)） |
| `VerboseLoggingMiddleware`（`aiofox.libs.downloadermiddlewares.debug`） | 900 | `VERBOSE_LOGGING` |
| `SnapshotMiddleware`（`aiofox.libs.downloadermiddlewares.snapshot`） | 950 | `SNAPSHOT_DIR` |

每个中间件的行为、设置与按请求的 `meta` 覆盖项见[内置中间件与缓存](./middlewares.md)。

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

### 4.2 内置媒体管道：`FilesPipeline` / `ImagesPipeline`

`aiofox.libs.pipelines` 提供两个下载 Item 所列媒体文件的管道，需在 `ITEM_PIPELINES` 里显式注册：

```python
ITEM_PIPELINES = {"aiofox.libs.pipelines.FilesPipeline": 1}
FILES_STORE = "files"   # 不设置则管道抛 NotConfigured，不参与处理
```

- Item 类需事先声明 URL 字段（`FILES_URLS_FIELD`，默认 `file_urls`）与结果字段（`FILES_RESULT_FIELD`，默认 `files`）——`Item` 只接受声明过的字段，结果字段漏声明会在写入时抛 `KeyError`；
- 文件按内容 SHA-1 命名，存为 `<STORE>/<哈希前两位>/<次两位>/<完整哈希>.<扩展名>`：内容相同只存一份，同一 URL 一次抓取里只下载一次，已存在的文件记 `status: "uptodate"`；
- 下载经由 `engine.download(request, spider)`，**全部下载器中间件照常生效**（重试、请求头、Cookie、缓存），计入 `downloader/*` 统计；一个文件下载失败只记警告与统计（`file_error_count`），Item 带着其余文件继续；
- `ImagesPipeline` 继承自文件管道（`aiofox.libs.pipelines.images.ImageException` 继承 `FileException`），按文件魔数校验图片；装了 Pillow（`pip install "aiofox[images]"`）后支持 `IMAGES_THUMBS` 缩略图与 `IMAGES_MIN_WIDTH` / `IMAGES_MIN_HEIGHT` 尺寸过滤。

可覆盖的钩子（`get_media_requests` / `media_content` / `file_path` / `media_downloaded` / `item_completed`）、全部设置与统计项见[文件与图片管道](./pipelines.md)。

### 4.3 内置数据库管道：`MongoPipeline` / `MySQLPipeline`

`aiofox.libs.pipelines` 另有两个把 Item 存进数据库的管道，同样需在 `ITEM_PIPELINES` 里显式注册，并装上驱动（`pip install "aiofox[mongodb]"` / `pip install "aiofox[mysql]"`）：

```python
ITEM_PIPELINES = {"aiofox.libs.pipelines.MongoPipeline": 300}
MONGO_URI = "mongodb://127.0.0.1:27017"
MONGO_DATABASE = "aiofox"   # 两者都设置后管道才启用；MySQL 对应 MYSQL_DB
```

- Item 先转成文档（时间 → ISO 文本、`Decimal` → 文本、`bytes` → base64 等），MongoDB 一个 Item 一个文档，MySQL 一个 Item 一行（表自动建，Item 是 `data` 列里的 JSON）；
- 攒批写入（`*_BATCH_SIZE` / `*_FLUSH_INTERVAL`），统计 `mongo_count` / `mysql_count` 等；发不出去的批次留着下一次再试，数据库明确拒绝的条目才放弃；
- 设置 `MONGO_UNIQUE_KEY` / `MYSQL_UNIQUE_KEY` 后，这个字段的每个值只存一条记录，后来的覆盖先来的；
- 两个管道共用 `BufferedPipeline`（`aiofox.libs.pipelines.buffer`）：攒批、定时刷写、失败重试和统计都在它里面，给它一个有 `open()` / `write()` / `close()` 的存储就是一个新的数据库管道。

写失败时的行为、唯一键的细节、自定义存储的写法与全部设置见[数据库管道](./databases.md)。

---

## 5. 扩展（Extensions）与信号系统（Signals）

### 5.1 内置扩展

- **`CoreStats`**（`aiofox.libs.extensions.corestats.CoreStats`）：监听 `spider_opened` / `spider_closed` / `item_scraped` / `item_dropped` / `response_received`，自动记录 UTC 起止时间（`datetime.now(timezone.utc)`）、耗时、抓取数、丢弃原因分布等统计。
- **`LogStats`**（`aiofox.libs.extensions.logstats.LogStats`）：每隔 `LOGSTATS_INTERVAL` 秒输出一次当前爬取速率（pages/min 与 items/min）、失败请求数和已用时间。
- **`PrometheusExporter`**（`aiofox.libs.metrics.prometheus.PrometheusExporter`）：`PROMETHEUS_ENABLED = True` 时在 `PROMETHEUS_HOST:PROMETHEUS_PORT` 上提供 `/metrics` 端点，以 Prometheus 文本格式给出运行指标；一个进程只有一个端点，随第一个启用的爬虫启动、最后一个结束而关闭。见[运行指标与 Prometheus](./metrics.md)。
- **`FeedExporter`**（`aiofox.libs.extensions.feedexport.FeedExporter`）：监听 `item_scraped`，把通过 Pipeline 的 Item 写入 `FEEDS` 配置的导出目标（JSON Lines / CSV，本地文件或标准输出）。CLI 的 `-o` / `-O` / `-t` 会写入同一配置；每个成功写入的 Item 计入统计项 `feedexport/success_count/<uri>`。受 `FEED_ENABLED` 控制，配置项见[配置手册 §2.12](./settings.md)。
- **`WebReporter`**（`aiofox.libs.webui.reporter.WebReporter`）：`WEB_REPORT_DIR` 设置后才生效（否则抛出 `NotConfigured`，对抓取没有影响）。监听 `spider_opened` / `spider_closed` / `item_scraped`，把这次抓取的进度写进该目录下一个属于它的子目录：`status.json` 是最新快照（开始时、每 `WEB_REPORT_INTERVAL` 秒、结束时各写一次，原子替换），`items.jsonl` 保留最近 `WEB_REPORT_ITEMS` 条 Item，`WEB_REPORT_LOG` 开启时日志另写一份到 `log.txt`；任务目录里还没有 `job.json` 时补写一份。往该目录放一个名为 `STOP` 的文件，抓取就按 `Ctrl+C` 的方式收尾。文件写不进去只记一次 ERROR，抓取照常进行。`aiofox web` 靠它读取任务的进度，见[Web UI](./webui.md)。
- **`NodeStatus`**（`aiofox.libs.extensions.nodestatus.NodeStatus`）：`NODE_STATUS_ENABLED = True` 时生效（否则抛出 `NotConfigured`）。监听 `spider_opened` / `spider_closed`，运行中每 `NODE_STATUS_INTERVAL` 秒把自己的状态写进 Redis 的一个哈希（键是 `NODE_STATUS_KEY` 加节点 id；内容是主机名、进程号、分片、状态、开始时间和各项统计），结束时写最后一次，带关闭原因并保留 `NODE_STATUS_TTL` 秒。Redis 写不进去只告警，抓取不受影响。`aiofox nodes` 读的就是它写的内容，见[分布式分片与节点状态](./distributed.md)。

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
| `request_reached_downloader` | 请求从下载槽的等待队列取出、进入下载器中间件之前（携带 `request`, `spider`） |
| `request_left_downloader` | **不发送**：常量只为兼容而保留 |
| `response_received` | 收到响应进入引擎时（携带 `response`, `request`, `spider`） |
| `response_downloaded` | 下载器拿到响应、交给引擎之前，早于 `response_received`（携带 `response`, `request`, `spider`） |
| `item_scraped` | Item 成功通过 Pipeline 时（携带 `item`, `response`, `spider`） |
| `item_dropped` | Item 被 `DropItem` 丢弃时（携带 `item`, `response`, `spider`, `exception`） |
| `item_error` | Item 在 Pipeline 发生非 `DropItem` 异常时（携带 `item`, `response`, `spider`, `failure`） |

两个下载信号并不总是成对出现：下载失败且没有中间件把它转成响应时，只有 `request_reached_downloader`；缓存命中、中间件把失败的请求转成的响应同样触发 `response_downloaded`（此时 `response.request` 已设置）。处理器可以是协程，下载器会等它执行完再继续；处理器里抛出的异常会被捕获，连同 traceback 记为 ERROR 日志，不影响抓取。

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

---

## 8. 引擎与爬虫生命周期（`ExecutionEngine` / `Scraper`）

### 8.1 在途请求跟踪

引擎的 `Slot.inprogress` 保存每一个「已从调度器取出、结果尚未被爬虫处理完」的请求：`task_beat` 批量取出请求时加入集合，直到响应（或下载失败）被 `Scraper` 处理完，才由 `engine.request_finished(request)` 移除并调用调度器的 `release(request)` 确认（Redis 队列借此把它从在途集合删除）。中间件返回**新请求**时（内置重试、自动路由到浏览器等），新请求立即被调度，原请求马上结束——在途占用随之转移。引擎的空闲判定（`spider_is_idle`）把在途请求、解析器积压与 `engine.download()` 的在途下载都算在内。

### 8.2 `engine.download(request, spider)`

不走调度器的直接下载入口：请求带着全部下载器中间件立即交给下载器，结果交给调用方——成功返回响应，下载失败（含重试耗尽）把异常抛给调用方，不进入 `errback`。文件 / 图片管道用它下载媒体；回调或管道里也可以直接 `await spider.crawler.engine.download(request, spider)`。这类下载不经过去重过滤、不入队，也不产生 `response_received_count`（没有回调处理它），`downloader/*` 统计照常；它们计入引擎忙碌状态（抓取不会在它完成前结束）；爬虫关闭时未完成的下载以异常收尾。

### 8.3 解析与优雅关闭

- `Scraper` 的解析循环用 `asyncio.Event` 等待新结果：响应（或失败）入队时事件被置位，循环立即被唤醒并逐条创建解析任务，不再轮询等待。
- `Ctrl+C` / `SIGTERM` 走正常关闭流程：每个打开的爬虫以 `shutdown` 为原因关闭（最多等待 `SHUTDOWN_TIMEOUT`，默认 10 秒）；解析器里排队或正在处理的请求（`Scraper.pending_requests()`）与调度器在途请求一起放回队列——绕过去重过滤器（指纹已被见过），持久化队列因此能续爬；再按一次信号才强制退出。
- 关闭原因：正常跑完为 `finished`（`JOBDIR` 状态清除），Ctrl+C / SIGTERM 为 `shutdown`（状态保留），`shell` 命令的引擎以 `shell` 为原因关闭。

单机续爬（`JOBDIR`）与 Redis 在途回收的完整机制见[断点续爬与 Redis](./persistence.md)。

---

## 9. 命令（Commands）

CLI 子命令都实现 `aiofox.commands.AiofoxCommand`（`syntax()` / `short_desc()` / `add_options()` / `run()`），由 `aiofox.cmdline` 按名称分发。除 `startproject` / `genspider` / `crawl` 等之外，还有两个调试与检查命令、两个与插件有关的命令、一个查看抓取节点进度的命令，和一个打开 Web UI 的命令：

- **`aiofox shell`**（`aiofox.commands.shell.Command`）：抓取一个 URL（或 `--snapshot FILE` 离线打开快照），进入带完整抓取上下文的控制台——`response` / `request` 已绑定，`fetch(url, browser=False, **kwargs)` 经引擎（全部下载器中间件生效）再抓，`view(response)` 用浏览器打开响应，`await_(coro)` 在引擎事件循环上执行协程，`-c CODE` 非交互执行一段代码。引擎运行在独立线程里为控制台服务，退出时以 `shell` 为原因关闭；该命令忽略 `JOBDIR` 并关闭 `STATS_DUMP`，不会读取或清掉进行中的抓取状态。
- **`aiofox list`**（`aiofox.commands.list.Command`）：加载 `NEWSPIDER_MODULE`（默认 `spiders/`）目录，打印每个爬虫的 `name`，每行一个、按名称排序；仅在项目目录内可用。
- **`aiofox plugins`**（`aiofox.commands.plugins.Command`）：列出已安装的插件（在入口点分组 `aiofox.plugins` 里声明了自己的包）和每个插件登记的中间件、管道、扩展与设置；在项目目录里运行时还标出哪些已被 `PLUGINS` 启用。加载不了的插件会说明原因，退出码为 1。
- **`aiofox newplugin <name> [project_dir]`**（`aiofox.commands.newplugin.Command`）：从 `aiofox/templates/plugin/` 生成一个可 `pip install` 的插件包（插件类、一个下载器中间件、一个 Item 管道、测试与 README），包名是 `aiofox_<name>`，默认建在 `aiofox-<name>/`。
- **`aiofox nodes [spider]`**（`aiofox.commands.nodes.Command`）：从 Redis 读出各个节点报告的状态（`NodeStatus` 扩展写的），按爬虫列出每个节点的主机、分片、状态、页数、Item 数、失败数、已用时间和开始时间，以及合计；`--watch` 持续刷新，`--json` 输出一次 JSON。连接取 `REDIS_URI` / `REDIS_TCP` 设置，不需要在项目目录内运行；Redis 连不上时退出码为 1。见[分布式分片与节点状态](./distributed.md)。
- **`aiofox web`**（`aiofox.commands.web.Command`，实现见 `aiofox.libs.webui`）：在项目目录内提供 Web UI（`aiohttp`，不引入新的运行时依赖），默认监听 `127.0.0.1:8090` 并打开浏览器。界面启动的每个抓取是一个独立的 `aiofox run` 子进程，输出写进任务目录；`Ctrl+C` 只结束界面，抓取继续运行。接口、任务目录与相关设置见[Web UI](./webui.md)。

全部选项与用法见[调试工具](./debugging.md)。插件的写法、优先级规则与两个命令的完整输出见[插件](./plugins.md)。

# 系统架构与运行原理

本文档从代码结构、异步数据流、依赖注入、并发背压与生命周期管理五个方面介绍 Aiofox 的内部设计。

---

## 1. 整体异步架构

Aiofox 借鉴 Scrapy 的组件分层架构，并完全基于 Python `asyncio` 事件循环重构建模（由 `anyio.run(..., backend='asyncio')` 驱动）：

```text
                      ┌─────────────────────────────────────┐
                      │           CrawlerProcess            │
                      │   (管理多个 Crawler 与信号退出)      │
                      └──────────────────┬──────────────────┘
                                         │ creates & runs
                                         ▼
                      ┌─────────────────────────────────────┐
                      │               Crawler               │
                      │  Settings / Signals / Stats / DI    │
                      │         Extensions / Spider         │
                      └──────────────────┬──────────────────┘
                                         │
                                         ▼
                      ┌─────────────────────────────────────┐
                      │           ExecutionEngine           │
                      │  ┌─────────────┐   ┌─────────────┐  │
                      │  │  task_beat  │   │ heart_beat  │  │
                      │  │ (批量拉取)  │   │ (空闲/GC)   │  │
                      │  └──────┬──────┘   └─────────────┘  │
                      └────┬────┴───────────────────────▲───┘
                           │                            │
               crawl()     │                            │ 新 Request
                           ▼                            │
            ┌──────────────────────────┐                │
            │        Scheduler         │                │
            │  MemoryScheduler (Queue) │                │
            │  RedisScheduler  (ZSET)  │                │
            │  ShardedRedisScheduler   │                │
            │  DupeFilter (请求去重)    │                │
            └─────────────┬────────────┘                │
                          │ async_next_request()        │
                          ▼                             │
            ┌──────────────────────────┐                │
            │        Downloader        │                │
            │  Slots (按域名 / 浏览器)  │                │
            │  DownloaderMiddleware    │                │
            │  Spider.process_* hooks  │                │
            │  DownloadHandler  (HTTP) │                │
            │  PlaywrightHandler (JS)  │                │
            └─────────────┬────────────┘                │
                          │ Response / Exception        │
                          ▼                             │
            ┌──────────────────────────┐                │
            │         Scraper          ├────────────────┘
            │  Spider.parse / callback │
            │  ItemPipelineManager     │
            │  Spider.process_item     │
            └─────────────┬────────────┘
                          │
                          ▼
                  Scraped Items ──► FeedExporter（JSON Lines / CSV）
```

---

## 2. 源码目录结构

```text
aiofox/
├── __init__.py                 # 导出 __version__ 与 call_grace_instance
├── __main__.py                 # python -m aiofox 入口
├── VERSION                     # 版本号文件（当前 1.0.0）
├── cmdline.py                  # CLI 命令发现、参数解析与执行分发
├── crawler.py                  # Crawler 与 CrawlerProcess
├── plugins.py                  # 插件：应用 PLUGINS、把插件写的配置压到 addon 优先级、查插件登记了什么
├── inject.py                   # 依赖注入容器（DependencyInjection / CSlot / call_grace_instance）
├── spider.py                   # Spider 基类
├── signals.py                  # 全局事件信号定义
├── signalmanager.py            # 基于 PyDispatcher 的同步/异步信号管理器
├── exceptions.py               # 核心异常与警告类
├── logformatter.py             # 抓取、解析、丢弃、异常日志格式化器
├── dupefilters.py              # 请求指纹与 MemoryDupeFilter / RedisDupeFilter 去重过滤器
├── item.py                     # Item / Field 声明式数据模型
├── exporters.py                # JsonLinesItemExporter / CsvItemExporter
├── commands/                   # CLI 子命令实现
│   ├── __init__.py             # AiofoxCommand / BaseRunSpiderCommand / AiofoxHelpFormatter
│   ├── startproject.py         # 创建项目脚手架
│   ├── new.py                  # startproject 的快捷命令
│   ├── genspider.py            # 生成项目内爬虫
│   ├── onespider.py            # 生成单文件爬虫
│   ├── crawl.py                # 按爬虫名启动抓取
│   ├── runspider.py            # 直接运行单文件爬虫
│   ├── run.py                  # 运行单文件或项目内爬虫
│   ├── shell.py                # aiofox shell：交互式调试控制台（可离线打开快照）
│   ├── list.py                 # aiofox list：列出项目内爬虫
│   ├── nodes.py                # aiofox nodes：从 Redis 读出各抓取节点报告的进度
│   ├── plugins.py              # aiofox plugins：列出已安装的插件和它们登记的组件
│   ├── newplugin.py            # aiofox newplugin：从模板生成插件包
│   ├── web.py                  # aiofox web：启动 Web UI（实现在 aiofox/libs/webui）
│   └── version.py              # 打印版本信息
├── core/
│   ├── engine.py               # ExecutionEngine 与引擎 Slot（task_beat / heart_beat、在途请求跟踪、engine.download）
│   ├── scraper.py              # Scraper 与解析 Slot（事件唤醒的回调调度与 Pipeline 执行）
│   ├── downloader/
│   │   ├── __init__.py         # Downloader 与下载 Slot（按域名 / 浏览器分组，并发、延迟、中间件串联）
│   │   ├── browser_pool.py     # BrowserPool：Playwright 浏览器与上下文池
│   │   └── handlers/           # 5 种 HTTP 下载后端 + Playwright 浏览器后端
│   │       ├── httpx.py        # HttpxDownloadHandler（默认）
│   │       ├── aiohttp.py      # AioHttpDownloadHandler
│   │       ├── requests.py     # RequestsDownloadHandler（asyncio.to_thread）
│   │       ├── curl_cffi.py    # CurlCffiDownloadHandler
│   │       ├── pyhttpx.py      # PyHttpxDownloadHandler
│   │       └── playwright.py   # PlaywrightDownloadHandler（meta["playwright"] 请求）
│   └── scheduler/
│       ├── __init__.py         # Scheduler 基类（入队前调用 DupeFilter；请求处理完后 release 确认；queue_for(request) 指定入哪个队列）
│       ├── memory.py           # 内存调度器（JOBDIR 单机续爬）
│       └── redis.py            # Redis 分布式调度器（worker 心跳与在途回收）与分片调度器 ShardedRedisScheduler
├── http/
│   ├── request/                # Request / FormRequest / JsonRequest
│   └── response/               # Response / TextResponse
├── middleware/
│   ├── manager.py              # MiddlewareManager 基类
│   ├── downloader.py           # 下载器中间件管理器
│   ├── itempipeline.py         # Item 管道管理器（执行前校验 Item）
│   ├── extension.py            # 扩展管理器
│   └── adaptive_concurrency.py # 自适应并发下载器中间件
├── libs/
│   ├── statscollectors.py      # StatsCollector / MemoryStatsCollector / DummyStatsCollector
│   ├── job.py                  # JobDir：JOBDIR 续爬状态目录的读写（crawl_state.pickle）
│   ├── proxypool.py            # ProxyPool / Proxy：代理池与每个代理的健康记录（失败次数、暂停、延迟）
│   ├── downloadermiddlewares/
│   │   ├── stats.py            # DownloaderStats 流量与状态码统计中间件
│   │   ├── retry.py            # RetryMiddleware 指数退避重试中间件
│   │   ├── hybridrouting.py    # HybridRoutingMiddleware：需要 JS 的页面自动改走浏览器
│   │   ├── proxypool.py        # ProxyPoolMiddleware：给请求分配代理，连接失败立即换（PROXY_POOL_ENABLED）
│   │   ├── bandetect.py        # BanDetectionMiddleware：标记被站点拒绝的响应，并换方式重新请求（BAN_DETECTION_ENABLED）
│   │   ├── redirect.py / cookies.py / defaultheaders.py / useragent.py / httperror.py
│   │   │                       # 按需开启的内置中间件（REDIRECT_ENABLED 等设置打开才生效）
│   │   ├── debug.py            # VerboseLoggingMiddleware：请求/响应头与正文的详细日志
│   │   ├── snapshot.py         # SnapshotMiddleware：每个响应存为离线快照（aiofox shell --snapshot）
│   │   └── autothrottle.py     # AutoThrottleMiddleware：按每个域名的响应延迟调节请求间隔（AUTOTHROTTLE_ENABLED）
│   ├── metrics/                # 运行指标：Counter / Gauge / Histogram 与进程级注册表、MetricsMiddleware、PrometheusExporter
│   ├── httpcache/              # HttpCacheMiddleware HTTP 缓存：middleware / policy；storage.py 的 CacheStorage 基类与磁盘存储，redis_storage.py 的 Redis 存储
│   ├── pipelines/              # FilesPipeline / ImagesPipeline：按内容哈希存储的文件与图片下载管道；MongoPipeline / MySQLPipeline（mongo.py / mysql.py，buffer.py 攒批、定时刷写与重试）
│   ├── webui/                  # Web UI（aiofox web）：server.py 启动与退出、app.py 的接口与页面、auth.py 登录、jobs.py 任务管理、reporter.py 进度上报、files.py 任务文件约定、static/ 构建好的界面
│   └── extensions/
│       ├── corestats.py        # CoreStats 核心起止时间与计数统计扩展
│       ├── logstats.py         # LogStats 周期速率日志扩展
│       ├── nodestatus.py       # NodeStatus：节点把自己的状态写进 Redis，供 aiofox nodes 查看（NODE_STATUS_ENABLED）
│       └── feedexport.py       # FeedExporter：把 Item 导出为 JSON Lines / CSV
├── queue/
│   ├── __init__.py             # BaseQueue（序列化/反序列化）
│   ├── compat.py               # pickle / json 序列化适配器
│   ├── convert.py              # Request <-> dict 序列化转换
│   ├── memory/_queue.py        # asyncio.Queue 内存队列
│   ├── redis/                  # 同步与异步 Redis ZSET 优先级队列（取出确认、在途回收）
│   ├── shards.py               # 分片：一个请求归哪一片（shard_of / shard_queue_key）
│   └── rabbitmq/_queue.py      # RabbitMQ 优先级队列封装
├── settings/
│   ├── __init__.py             # Settings / BaseSettings / 优先级管理
│   └── default_settings.py     # 框架全部默认配置
├── templates/                  # startproject / genspider / onespider 的代码模板，与 newplugin 的插件包模板（plugin/）
└── utils/                      # 工具集（log / tools / common / signal / ossignal / curl / template / othtypes）
```

---

## 3. 核心运行机制详解

### 3.1 依赖注入系统（`aiofox/inject.py`）

Aiofox 使用元类 `object_ref` + `call_grace_instance()` 实现轻量依赖注入，使核心组件和用户 Spider 无需手动传入 `logger` 或互相硬编码导入：

- **三组注册表**（定义在 `aiofox/settings/default_settings.py`）：
  - `DI_CONFIG`：实例级组件（`scheduler`、`log_formatter`、`extension`），在 `Crawler.crawl()` 阶段由 `DependencyInjection.inject_runner()` 实例化并存入 `Crawler.DI`。
  - `DI_CONFIG_CLS`：全局类/模块级依赖（`request`、`response`、`form_request`、`json_request`、`logger`、`log`、`exceptions`、`tools`、`downloader_middleware`、`item_processor`），缓存在单例 `CSlot` 中，所有通过 `call_grace_instance` 创建的对象均可通过 `self.di.get("<key>")` 获取。
  - `DI_CREATE_CLS`：按名称动态构造的组件映射（`crawler`、`crawler_process`、`engine`、`spider`、`downloader_handler`、`stats`、`scraper`、`downloader`）。
- **自动注入属性**：任何通过 `call_grace_instance()` 包装的类（包括 `Spider`），都会自动挂载：
  - `self.di`：全局 `CSlot` 容器
  - `self.logger`：已按项目配置初始化好的 `loguru.logger`

### 3.2 请求处理链路

1. **初始请求生产**：`ExecutionEngine.open_spider()` 启动 `heart_beat` 和 `task_beat` 两个后台任务，并从 `spider.start_requests()` 不断取出初始 `Request` 调用 `engine.crawl()` 送入 `Scheduler`。调度器在入队前调用 `DUPEFILTER_CLASS` 做去重（`Request.dont_filter = True` 的请求除外），重复请求被丢弃并计入 `dupefilter/filtered`。
2. **批量调度节拍（`task_beat`）**：
   - 检查背压条件 `_needs_backout()`（下载器或解析器积压时暂停拉取，休眠 `TASK_BEAT_IDLE_SLEEP`）。
   - 未触发背压时，每次最多批量拉取 `TASK_BEAT_BATCH_SIZE`（默认 `100`）个请求交给 `Downloader.fetch()`。
   - 有请求时休眠 `TASK_BEAT_ACTIVE_SLEEP`（默认 `0.2s`），无请求时休眠 `TASK_BEAT_IDLE_SLEEP`（默认 `1.0s`），避免空转占满 CPU。
3. **下载与中间件流转（`Downloader._download`）**：
   - `fetch()` 按请求划分下载 Slot（默认以主机名为键；`meta["playwright"] = True` 的请求进入独立的 `playwright:<host>` Slot），后台队列泵按各 Slot 的并发与延迟依次放行请求。
   - 正序执行 `DOWNLOADER_MIDDLEWARES` 的 `process_request()` → 若 Spider 定义了 `process_request()` 则再执行之。
   - 若返回 `None` 或 `Request`，交给对应的 `DownloadHandler` 执行真实网络 IO（浏览器请求走 Playwright 处理器，其余走 `DOWNLOAD_HANDLER`）。
   - 若下载抛异常：逆序执行 `DOWNLOADER_MIDDLEWARES` 的 `process_exception()`；仅当没有中间件把它转换成 `Response` / `Request` 时再执行 Spider 的 `process_exception()`。
   - 若正常返回响应：逆序执行 `DOWNLOADER_MIDDLEWARES` 的 `process_response()`；仅当结果是响应（而非中间件产生的重试 `Request`）时再执行 Spider 的 `process_response()`。
   - 若最终产物是 `Request`，引擎将其重新送回调度队列，**原始请求随即结束**（在途占用转移到新请求；内置 `RetryMiddleware` 的重试请求带 `dont_filter = True`，自定义中间件手动重新调度时需自行设置）；若是 `Response` 或异常，则交由 `Scraper.enqueue_scrape()`。
4. **解析与数据落盘（`Scraper`）**：
   - 请求从被取出到**响应被爬虫处理完**一直处于引擎的在途集合（`Slot.inprogress`）；`Scraper` 处理完成后才由 `engine.request_finished()` 释放，并调用调度器的 `release()` 确认（Redis 队列借此把它从在途集合删除，见[断点续爬与 Redis](./persistence.md)）。
   - `Scraper._scrape_next()` 消费响应队列——结果入队时置位 `asyncio.Event` 立即唤醒循环，不再轮询——调用 `request.callback`（未指定则走 `spider.parse`），异常则走 `request.errback`。回调应是异步生成器；返回 `None`、单个 `Request` / `dict` 或其列表的普通协程同样被接受。
   - 对回调异步产出的每个对象，在 `CONCURRENT_ITEMS` 信号量保护下处理：
     - `Request` → 送回 `engine.crawl()` 进入下一轮调度
     - `dict` 或 `aiofox.item.Item`（Item） → `ItemPipelineManager` 先校验带 `validate()` 的 Item，再依次经过 `ITEM_PIPELINES` 的 `process_item()` → 若 Spider 定义了 `process_item()` 再执行之 → 发出 `signals.item_scraped`（若抛 `DropItem` 则发出 `signals.item_dropped`，其他异常发出 `signals.item_error`）
   - `FeedExporter` 监听 `item_scraped`，把通过全部 Pipeline 的 Item 写入 `FEEDS`（CLI 的 `-o` / `-O` / `-t`）配置的目标。

除调度链路外，引擎还提供 `engine.download(request, spider)`：请求**不经过调度器**（不过滤重复、不入队），带着全部下载器中间件直接下载，响应或异常直接返回给调用方；文件 / 图片管道（[文件与图片管道](./pipelines.md)）用它下载 Item 所列媒体，回调里也可 `await` 它取单页结果。请求经过的内置下载器中间件清单见[内置中间件与缓存](./middlewares.md)。

### 3.3 背压控制与内存优化

- **下载侧背压**：`Downloader.needs_backout()` 在 `len(self.active) >= CONCURRENT_REQUESTS` 时返回 `True`；每个下载 Slot 的并发度由 `CONCURRENT_REQUESTS_PER_IP`（若 > 0）或 `CONCURRENT_REQUESTS_PER_DOMAIN` 决定，不同主机（以及浏览器请求）各自拥有独立额度。自适应并发中间件通过 `Downloader.set_total_concurrency()` 在运行期同时调整全局上限与各 Slot 的并发，不修改已冻结的 `Settings`。
- **解析侧背压**：`Scraper.Slot` 按已入队但未处理完的响应字节总量统计 `active_size`（每条最少按 `1024` 字节计），当 `active_size > SCRAPER_SLOT_MAX_ACTIVE_SIZE`（默认 `5,000,000` 字节）时触发背压，防止响应在内存中无限堆积导致 OOM。
- **周期心跳与垃圾回收（`heart_beat`）**：
  - 每 5 秒检查一次引擎是否空闲（`spider_is_idle()`）、输出 `<logstats: ...>` 队列与并发状态调试日志。
  - 当 `GC_ENABLED = True` 时，每 `GC_FREQUENCY`（默认 `10`）次心跳执行一次 `gc.collect()` 主动回收循环引用内存。

### 3.4 空闲关闭与信号退出

- **空闲检测**：当 `start_requests` 耗尽、调度队列为空、下载器 `active`/`transferring` 为空且解析器 `queue`/`active` 为空时，引擎触发 `signals.spider_idle`。
  - 默认 `SPIDER_IDLE = False`：直接进入 `close_spider(spider, reason='finished')` 优雅收尾并打印 `StatsCollector` 汇总。
  - 若设 `SPIDER_IDLE = True`：`Spider.spider_idle()` 会抛出 `DontCloseSpider`，保持爬虫常驻运行（适合 Redis 持续消费任务）。
- **操作系统信号处理**：
  - 第一次收到 `SIGINT` / `SIGTERM`：触发 `_graceful_stop_reactor()`，先按正常流程关闭每个打开的爬虫——原因 `shutdown`，每个爬虫最多等待 `SHUTDOWN_TIMEOUT`（默认 10 秒）；在途请求与解析器里尚未处理的结果放回调度器队列，持久化抓取状态落盘（`JOBDIR` 状态保留，`finish_reason` 记为 `shutdown`），随后才取消剩余任务并调用 `CrawlerProcess.stop()`。
  - 第二次收到信号：触发 `_force_stop_reactor()`，立即停止事件循环强制退出。

调度器层面的续爬（`JOBDIR` 快照）与 Redis 队列的确认、在途回收见[断点续爬与 Redis](./persistence.md)；把一次抓取分片给几个节点、看各节点的进度见[分布式分片与节点状态](./distributed.md)；`aiofox shell` / `aiofox list` / 详细日志 / 离线快照等调试手段见[调试工具](./debugging.md)。

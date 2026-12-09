# 高频问题与源码级踩坑指南（FAQ）

本文档汇总了 Aiofox 在实际开发与迁移过程中最容易遇到的问题，所有解释均基于当前源码实现。

---

## Q1：Redis 分布式模式下报 `ValueError: Function ... is not an instance method`？

**原因**：
`aiofox/queue/convert.py` 中的 `request_to_dict()` 会将 `callback` 和 `errback` 反查为 Spider 的方法名字符串存入 Redis，出队时再由 `getattr(spider, name)` 还原。因此**不能传入 `lambda`、嵌套局部函数或模块级普通函数**。

**解决**：
将回调函数定义为 Spider 类的实例方法，通过 `self.parse_detail` 传入：

```python
# 错误
yield Request(url, callback=lambda r: self.handle(r))

# 正确
yield Request(url, callback=self.parse_detail, cb_kwargs={"tag": "detail"})
```

---

## Q2：普通 `Request(method="POST", body=...)` 经 Redis 队列后请求体丢失？

**原因**：
查看 `aiofox/queue/convert.py` 中的 `request_from_dict()`：反序列化还原请求体时，框架会依据 `_class` 字段识别 `FormRequest` 和 `JsonRequest` 并恢复 `body` / `json` 字典；普通 `Request` 的 `body` 不会被自动恢复。

**解决**：
分布式模式下发送 POST 表单或 JSON 请求时，统一使用 `FormRequest(formdata=...)` 或 `JsonRequest(jsondata=...)`（并通过 `call_grace_instance` 构造）。

---

## Q3：重写了 `start_requests()` 后，为什么内存模式报 `Crawler not found task exists in spider.start_urls`？

**原因**：
`aiofox/crawler.py` 第 54 行在启动前会对内存调度器执行检查：

```python
if not self.spider.start_urls and "memory" in self.settings['SCHEDULER']:
    raise self.di.get("exceptions").UsageError("Crawler not found task exists in spider.start_urls.")
```

因此即使完全重写了 `start_requests()`，如果 `start_urls` 为空也会触发该校验。

**解决**：
在内存调度模式下保留至少一个非空 `start_urls`（例如放入口 URL 列表，并在 `start_requests()` 中遍历它）。

---

## Q4：为什么在 `Spider.custom_settings` 中修改 `DOWNLOAD_HANDLER` 或 `SCHEDULER` 没有生效？

**原因**：
`aiofox/utils/tools.py` 中的 `get_project_settings()` 在项目启动初期就把 `SCHEDULER` 和 `DOWNLOAD_HANDLER` 绑定到了 `DI_CONFIG['scheduler']` 与 `DI_CREATE_CLS['downloader_handler']`。后续 `Crawler.__init__()` 合并 `Spider.custom_settings` 时，不会重新刷新全局变量 `settings_ins['DI_CREATE_CLS']`。

**解决**：
将 `DOWNLOAD_HANDLER` 和 `SCHEDULER` 配置在以下任一位置：
1. 项目 `settings.py` 中（推荐）；
2. 环境变量中：`AIOFOX_DOWNLOAD_HANDLER=...`、`AIOFOX_SCHEDULER=...`。

---

## Q5：运行期间调用 `crawler.settings.set(...)` 报 `TypeError: Trying to modify an immutable Settings object`？

**原因**：
`Crawler.__init__()` 在初始化完成后会调用 `self.settings.freeze()` 将配置对象冻结为不可变状态，防止运行中意外篡改全局配置。

**解决**：
- 业务动态状态不要回写到 `crawler.settings`，改为存放在 Spider 实例属性、中间件实例属性或 `request.meta` 中；
- 若在单元测试或插件中测试动态调参逻辑，可先用 `settings.copy()` 生成未冻结副本；
- 需要在运行期调整并发时，调用 `crawler.engine.downloader.set_total_concurrency(n)`：它直接修改运行中的下载器（全局上限与各域名 Slot 的并发一起按比例缩放），不涉及 `Settings`；内置的自适应并发中间件就是这样实现的。

---

## Q6：`-o` / `-O` 导出是怎么工作的？为什么 `out.json` 里的数据不全，或者不是 JSON 数组？

**原因**：
`-o` / `-O` / `-t` 由 `BaseRunSpiderCommand` 转换成 `FEEDS` 配置，交给内置的 `FeedExporter` 扩展：它监听 `item_scraped`，把**通过全部 Pipeline 的 Item** 逐条写入目标文件。

- 导出文件在爬虫启动时就创建。最终没有数据，通常是 Item 被 Pipeline 以 `DropItem` 丢弃或处理出错（触发 `item_error`），也可能是 `FEED_ENABLED = False` 关闭了导出。
- `.json` / `.jsonl` / `.jl` / `.ndjson` 扩展名对应的都是 **JSON Lines**（每行一个 JSON 对象），不是 JSON 数组——这样才能边抓边写、多次追加。

**解决**：
- `-o FILE` 追加写入，`-O FILE` 覆盖写入；CSV 追加时不会重复写表头。
- 输出到标准输出（`-o -`）或扩展名无法识别时，用 `-t jsonlines`（别名 `json` / `jsonl` / `ndjson`）或 `-t csv` 指定格式。
- 需要固定字段顺序、按爬虫名 / 时间命名文件（`%(name)s` / `%(time)s`）时，直接在 `settings.py` 中配置 `FEEDS`，见[配置手册 §2.12](./settings.md)。
- 仍需自定义落盘逻辑（写数据库等）时，继续使用 `ItemPipeline`（推荐，见 [示例手册：JSONL 落盘](./examples.md#4-自定义-item-pipeline-数据落盘jsonl)）或在单文件爬虫的 `process_item(self, item)` 中自行写入。

---

## Q7：爬虫抓完后一直不退出，或者 Redis 队列刚空就立刻退出了？

**原因**：
由 `SPIDER_IDLE` 控制（`aiofox/spider.py` 的 `spider_idle()` 监听 `signals.spider_idle`）：
- `SPIDER_IDLE = False`（`default_settings.py` 默认值）：队列和下载/解析槽均空闲时，引擎自动关闭爬虫。
- `SPIDER_IDLE = True`：`spider_idle()` 抛出 `DontCloseSpider`，爬虫保持常驻等待新请求。

此外，引擎的空闲判定还包括**在途请求**（已从调度器取出、响应尚未被爬虫处理完的请求，以及 `engine.download()` 的在途下载）与调度器的 `has_pending_requests()`。`RedisScheduler` 的实现里，队列空了但**其它存活 worker 仍有在途请求**时同样算「有活干」——那些请求的回调可能产出新任务，本 worker 不会退出。分片调度器 `ShardedRedisScheduler` 的节点等的是**其它有存活节点的分片**的排队和在途请求；没人负责的分片不拖住它，留在那一片队列里的请求等这一片的节点下次启动。

**解决**：
- 一次性采集任务：确保 `SPIDER_IDLE = False`；
- Redis 分布式常驻消费：设置 `SPIDER_IDLE = True`；
- Redis 多 worker 下，先干完的 worker 会等其它存活 worker 的在途请求（那些请求可能产出新任务），属预期行为；确实要提前结束就 `Ctrl+C`（走正常关闭，见 Q17）；
- 分片抓取结束后发现有一片没抓完：这一片还没有节点启动过，`aiofox crawl <spider> -s SHARD_ID=<那一片>` 启动它即可接着抓，见[分布式分片与节点状态](./distributed.md)。

---

## Q8：Windows 终端输出日志图标乱码或字符错位怎么办？

**原因**：
部分 Windows 控制台使用 GBK 编码，或对 VS16 emoji（如 `⚠️`）渲染宽度为 2 列但光标只前进 1 列。

**解决**：
`aiofox/utils/log.py` 已内置自动适配机制：
- 自动检测 `sys.stdout.encoding`，不支持 Unicode 图标时自动去掉图标；
- Windows 下自动对窄基字符 VS16 图标补空格防重叠；
- 如需手动彻底关闭控制台图标，可在 `settings.py` 中设 `LOG_ICON = False`；文件日志默认已关闭图标（`LOG_FILE_ICON = False`）。

---

## Q9：升级到 Python 3.12 后，`httpx` 代理或自定义下载器报错？

**原因**：
`httpx >= 0.28` 移除了 `AsyncClient(proxies=...)`，改为 `proxy=`（单字符串）和 `mounts=`（字典映射）；`aiohttp >= 3.10` 弃用了 `TCPConnector(verify_ssl=False)` 并在无运行事件循环时限制创建 `TCPConnector`。

**解决**：
Aiofox `0.1.0` 已在内置 `HttpxDownloadHandler` 与 `AioHttpDownloadHandler` 中完成适配。如你有自定义下载器子类，请同步：
- `httpx`：改用 `proxy=` / `mounts=`、`content=`（bytes）、`await response.aread()`；代理和 Cookie 罐都在客户端上，逐请求换代理或带 Cookie 时不能让多个请求共用一个客户端（内置处理器把客户端借给单个请求，用完清空 Cookie 罐）；`httpx >= 0.29` 弃用了逐请求的 `cookies=`；
- `aiohttp`：在异步方法内惰性创建 `TCPConnector`、用 `aiohttp.ClientTimeout(total=...)`；证书校验由 `DOWNLOAD_TLS_VERIFY` 决定（默认校验），不要再写死 `ssl=False`，见 Q22。

---

## Q10：统计中的 `start_time` / `finish_time` 与 `datetime.now()` 相减报 `TypeError: can't subtract offset-naive and offset-aware datetimes`？

**原因**：
Python 3.12 弃用了 `datetime.utcnow()`，`CoreStats` 已升级为 timezone-aware 的 `datetime.now(timezone.utc)`。

**解决**：
在你的扩展或脚本中也使用带时区的 UTC 时间：

```python
from datetime import datetime, timezone

elapsed = (datetime.now(timezone.utc) - stats.get_value("start_time")).total_seconds()
```

---

## Q11：如何排查爬取慢、卡顿或内存持续增长？

1. **查看 5 秒心跳日志**（设 `LOG_LEVEL = "DEBUG"`）：
   观察 `<logstats: ...> transferring / queue / active / ingress / scraper-active / scraper-queue / scraper-size`：
   - `active` 长期等于 `CONCURRENT_REQUESTS` → 下载慢或目标站响应慢，可适当提高 `CONCURRENT_REQUESTS_PER_DOMAIN` 或检查代理延迟；
   - `scraper-size` 接近 `SCRAPER_SLOT_MAX_ACTIVE_SIZE`（默认 5 MB）→ 解析或 Pipeline 写入过慢，需优化 `process_item` 为异步非阻塞或提高 `CONCURRENT_ITEMS`。
   - `queue` 持续有积压而 `transferring` 不高 → 是各域名 Slot 的并发上限（`CONCURRENT_REQUESTS_PER_DOMAIN`）或 `DOWNLOAD_DELAY` 在限速，属于按域名隔离的预期行为，见 Q14。
2. **调整内存回收频率**：确认 `GC_ENABLED = True`，内存敏感场景可将 `GC_FREQUENCY` 从 `10` 调小（如 `5`）。
3. **CPU 热点剖析**：使用 `aiofox crawl <spider> --profile run.prof`，再用 `python -m pstats run.prof` 分析耗时函数。

---

## Q12：重新调度同一个 URL（手动重试 / 重复抓取）时，请求被悄悄丢掉了？

**原因**：
调度器入队前会经过去重过滤器（默认 `MemoryDupeFilter`），指纹由 HTTP 方法 + 规范化 URL + 请求体计算。在 `process_response` 里 `return request`（或 `request.copy()`）把失败请求原样送回调度器的旧写法，现在会被判定为重复而丢弃——统计项 `dupefilter/filtered` 会增加，`DUPEFILTER_DEBUG = True` 时能看到 DEBUG 日志。

**解决**：
- 超时、连接错误与 429 / 5xx 已由内置 `RetryMiddleware` 自动处理（见 Q13），通常不再需要手动重试；
- 确需手动重新调度时设置 `dont_filter`：

  ```python
  async def process_response(self, request, response, spider):
      if response.status == 403:
          retry = request.copy()
          retry.dont_filter = True
          return retry
      return response
  ```

- 需要周期性重复抓取同一页面时，在构造 `Request` 时传 `dont_filter=True`；整个爬虫都不需要去重则设置 `DUPEFILTER_CLASS = None`。

---

## Q13：失败的请求为什么被自动重试了？怎么关闭或调整？

**原因**：
内置 `RetryMiddleware`（权重 550）默认开启（`RETRY_ENABLED = True`）：响应状态码在 `RETRY_HTTP_CODES`（默认 408 / 429 / 500 / 502 / 503 / 504 / 522 / 524）内，或下载抛出超时 / 连接类异常时，最多重试 `RETRY_TIMES`（默认 2）次。每次重试按指数退避等待（`RETRY_BACKOFF_BASE × 2^(n-1)`，上限 `RETRY_BACKOFF_MAX`），429 / 503 带 `Retry-After` 时取较大值。重试请求带 `dont_filter = True`，不会被去重过滤。

**解决**：
- 关闭全部重试：`RETRY_ENABLED = False`；关闭单个请求：`Request(url, meta={"dont_retry": True})`；
- 调整次数与间隔：`RETRY_TIMES`、`RETRY_BACKOFF_BASE`、`RETRY_BACKOFF_MAX`、`RETRY_HTTP_CODES`；
- 观察重试情况：统计项 `retry/count`、`retry/max_reached`、`retry/status_code_count/<code>`、`retry/exception_type_count/<异常>`；
- 自己实现重试中间件时，在 `DOWNLOADER_MIDDLEWARES` 中把 `"aiofox.libs.downloadermiddlewares.retry.RetryMiddleware"` 设为 `None`，避免两套逻辑叠加。

---

## Q14：`CONCURRENT_REQUESTS` 调得很大，对单个站点为什么还是只有 8 个并发？

**原因**：
下载器按**主机名**划分 Slot，每个 Slot 的并发受 `CONCURRENT_REQUESTS_PER_DOMAIN`（默认 8）限制，`DOWNLOAD_DELAY` 也按 Slot 计时；`CONCURRENT_REQUESTS` 只是全局上限。

**解决**：
- 单站点提速：提高 `CONCURRENT_REQUESTS_PER_DOMAIN`（或用非 0 的 `CONCURRENT_REQUESTS_PER_IP` 覆盖）；
- 多域名天然并行：不同主机各有独立额度、互不排队；想让一组主机共用同一额度（例如同一站点的多个子域名），给这些请求设置相同的 `meta["download_slot"]`；
- 运行期动态调整：开启 `ADAPTIVE_CONCURRENCY_ENABLED`，中间件通过 `Downloader.set_total_concurrency()` 调整运行中的下载器，各 Slot 并发按比例缩放，不修改已冻结的 `Settings`（见 Q5）；
- 想按站点的反应速度自动放慢：开启 `AUTOTHROTTLE_ENABLED`，每个域名的请求间隔跟着它的响应延迟走，被拒绝（429、5xx）时立刻放慢，见[内置中间件与缓存 §10](./middlewares.md#10-自动限速autothrottle)。

---

## Q15：`-L WARNING`、`--nolog`、`--logfile` 现在生效吗？

生效。`CrawlerProcess` 启动时会按**最终配置**（项目 `settings.py`、`-s NAME=VALUE`、命令行选项）重新配置 logger：

- `-L LEVEL` / `-s LOG_LEVEL=LEVEL`：控制台与文件日志的级别；
- `--nolog`：等价于 `LOG_ENABLED = False`，移除全部日志处理器；
- `--logfile FILE`：等价于 `LOG_FILE = True` + `LOG_FILENAME = FILE`，日志同时输出到控制台与该文件。

直接创建 `Crawler`（未经 `CrawlerProcess`）的脚本不会触发这次重配置，只会使用导入 `aiofox.utils.log` 时的配置；需要时自己调用 `aiofox.utils.log.apply_log_settings(settings)`。`aiofox shell` 不经过 `CrawlerProcess`，由命令自己应用这些选项。

---

## Q16：使用 `meta["playwright"] = True` 后请求报 `NotConfigured`，提示 Playwright 不可用？

**原因**：
浏览器下载是按需加载的：第一个带 `meta["playwright"] = True` 的请求出现时才导入 Playwright 并启动浏览器。两种提示分别对应：`Playwright is not installed`——当前环境没有安装 `playwright` 包；`Playwright has no browser binary installed`——装了包但没有下载浏览器内核。

**解决**：

```bash
pip install aiofox[playwright]
python -m playwright install chromium
```

网络受限时可先设置 `PLAYWRIGHT_DOWNLOAD_HOST` 指向镜像再执行第二条命令。该失败会作为这一个请求的下载异常上报（ERROR 日志，并进入 `process_exception` / `errback` 链），其余 HTTP 请求不受影响。浏览器进程崩溃时框架会自动重启浏览器并重试当前请求（`PLAYWRIGHT_MAX_RESTARTS`）；页面超时与网络错误会被转换成 `TimeoutError` / `ConnectionError`，由内置重试处理（见 Q13）。详见 [Playwright 浏览器渲染](./playwright.md)。

---

## Q17：`Ctrl+C` 之后在途请求会丢吗？下次怎么从断点继续爬？

**正常关闭不会丢**。`Ctrl+C` / `SIGTERM` 不再直接杀掉任务，而是走正常关闭流程：每个打开的爬虫以 `shutdown` 为原因关闭（最多等待 `SHUTDOWN_TIMEOUT`，默认 10 秒），正在下载、排队等待解析的请求放回调度器；再按一次 `Ctrl+C` 才立即退出。

**单机续爬**：在 `custom_settings`（或 `settings.py`）里设置 `JOBDIR`（如 `"crawl-state/my_spider"`）。队列里的请求、在途请求与去重指纹会每 `JOBDIR_SAVE_INTERVAL`（默认 30 秒）以及关闭时写入该目录（先写临时文件再原子替换）；下次用**同一个 `JOBDIR`** 启动，日志出现 `Resuming crawl from …`，`start_requests()` 被跳过。`finish_reason == "finished"`（正常跑完）时状态文件自动删除；`shutdown` 或进程被杀则保留，供下次续爬。

**Redis 多 worker**：不需要 `JOBDIR`。worker 被强杀后超过 `REDIS_WORKER_TTL`（默认 30 秒）没有心跳，它在途的请求由任意存活 worker 放回队列；存活 worker 卡住的请求在 `REDIS_INFLIGHT_TIMEOUT`（默认 600 秒，`0` 关闭）后被放回。续爬依赖同一个爬虫名（队列键与指纹键都带 `%(spider)s`）。

**注意**：中断后新增的种子不会生效（续爬跳过 `start_requests()`）；两次快照之间完成的请求会被再抓一次；lambda 回调的请求无法保存（日志 `Cannot save request …`），`meta` 里也不能放不可 pickle 的对象（见 Q18）。详见[断点续爬与 Redis](./persistence.md)。

---

## Q18：日志出现 `Dropping <GET …>: the queue cannot encode it`，请求被丢了？

**原因**：
调度队列先把请求序列化再入队（内存队列用 pickle，Redis 队列用 JSON）。`request.meta` 里放了 lambda、闭包、局部函数等**不可序列化**的对象时，序列化抛异常；调度器捕获后只丢弃这一个请求（ERROR 日志、统计项 `scheduler/enqueued/error` 加 1），不让整个抓取挂掉。

**解决**：
`meta` 里只放可序列化的数据（字符串、数字、布尔、列表、字典）。需要按它分支行为时传一个标识（如 `meta["task"] = "detail"`），在回调里判断；回调本身也要是爬虫的实例方法（见 Q1）。

---

## Q19：不想事先判断哪个页面要 JS 渲染，能自动路由到浏览器吗？

可以。开启 `AUTO_BROWSER_ENABLED = True` 后，请求先照常走 HTTP，响应需要浏览器时由内置的 `HybridRoutingMiddleware`（权重 800，登记在 `DOWNLOADER_MIDDLEWARES_BASE`）自动带 `meta["playwright"] = True` 重新请求一次，回调无需区分来源。命中任一规则即路由：

- `AUTO_BROWSER_URL_PATTERNS`：URL 命中任一正则（如 `[r"/js/"]`）；
- `AUTO_BROWSER_STATUS_CODES`：状态码在列表里（如 `[403, 521]`）；
- `AUTO_BROWSER_MISSING_SELECTORS`：这些 CSS 选择器一个都不在页面里（只检查 HTML 响应）；
- 爬虫定义 `needs_browser(self, response)` 钩子且返回真（可以是协程函数）。

路由后的请求带 `meta["auto_routed"]`（命中的规则名），**只路由一次**；统计项 `hybrid/routed` 与 `hybrid/routed/<规则>` 记录次数；浏览器请求、已路由的请求与缓存命中的响应不会被再次检查。代价是每个被路由的页面多一次 HTTP 请求。完整示例见 [`example/auto_routing_quotes.py`](../example/auto_routing_quotes.py)，规则细节见[内置中间件与缓存 §2](./middlewares.md#2-自动路由到浏览器)。

---

## Q20：用了 `FilesPipeline`，文件为什么没下载？

两个最常见的坑，日志里都不显眼：

1. **`FILES_STORE` 没设置**。管道在 `from_crawler` 里发现 `FILES_STORE`（图片管道是 `IMAGES_STORE`）为空就抛 `NotConfigured`，整个管道不参与处理：启动日志里只有一条 `Disabled FilesPipeline: FILES_STORE is not set` 警告，抓取照常进行，Item 原样通过，只是不下载。在 `settings.py`（或 `custom_settings`）里设置 `FILES_STORE = "files"` 即启用，同时要在 `ITEM_PIPELINES` 里注册 `"aiofox.libs.pipelines.FilesPipeline"`。
2. **Item 没声明结果字段**。管道下载完要把记录写进 `FILES_RESULT_FIELD`（默认 `files`）字段；`Item` 只接受声明过的字段，未声明时写入抛 `KeyError`，作为 Item 处理错误记进日志与统计，错误信息会提示声明 `files = Field(py_type=list)`。待下载 URL 的字段名也要对上 `FILES_URLS_FIELD`（默认 `file_urls`）。

另外，记录里 `"status": "uptodate"` 表示该文件此前已下载过（按内容 SHA-1 命名，内容相同只存一份），不是没下载。详见[文件与图片管道](./pipelines.md)。

---

## Q21：想离线调试一个页面（不重复请求站点），怎么做？

两步离线调试：

1. **保存快照**：`settings.py` 里设 `SNAPSHOT_DIR = "snapshots"`，抓一遍，之后每个响应连同其请求各存为一个 pickle 文件（文件名是「方法 + URL」的哈希；`meta["dont_snapshot"] = True` 可排除单个请求）。
2. **离线打开**：`aiofox shell --snapshot snapshots/<哈希>.pickle`，在带完整上下文的控制台里慢慢试选择器，全程不联网。

`shell` 也可以直接抓线上页面：`aiofox shell <url>`（`--browser` 用 Playwright 渲染，`--spider NAME` 复用项目爬虫的钩子与 `custom_settings`，`-c CODE` 非交互执行一段代码便于写进脚本；配合 `HTTPCACHE_ENABLED` 缓存也常用）。只打开自己生成的快照：pickle 文件会执行其中包含的代码。详见[调试工具](./debugging.md)。

---

## Q22：从 0.2.0 升级后，用 `AioHttpDownloadHandler` 抓 HTTPS 站点连不上，日志里有证书错误？

**原因**：
0.2.0 的 aiohttp 处理器不校验证书（连接器写死了 `ssl=False`）。0.3.0 起它和其他处理器一致，默认校验 HTTPS 证书（`DOWNLOAD_TLS_VERIFY = True`）。自签名、已过期或证书链不完整的站点会因此连接失败（aiohttp 报 `ClientConnectorCertificateError`，httpx 报 `SSL: CERTIFICATE_VERIFY_FAILED`）。

**解决**：
确认站点可信后，在 `settings.py` 里设 `DOWNLOAD_TLS_VERIFY = False`。它对 httpx / aiohttp / requests / curl_cffi 四个处理器都生效，关闭校验时日志会提示一次；对浏览器请求不生效。

---

## Q23：`REQUESTS_SESSION_STATS` 还有用吗？

没有了。0.3.0 起 httpx / aiohttp / requests / curl_cffi 处理器默认复用连接，留在 `settings.py` 里的 `REQUESTS_SESSION_STATS` 不产生任何效果，可以删掉。想回到每个请求新建客户端，用 `DOWNLOAD_KEEP_ALIVE = False`，见[核心组件指南 1.2 节](./components.md)。

---

## Q24：在终端里启动的爬虫，为什么没有出现在 `aiofox web` 的任务列表里？

**原因**：
界面只读取它的任务目录（`WEB_JOBS_DIR`，默认 `.aiofox/jobs`）。在别处启动的抓取要设置 `WEB_REPORT_DIR` 才会把进度写进一个任务目录；没设置，或者设置成了另一个目录，界面就看不到它。

**解决**：
在项目的 `settings.py` 里加上 `WEB_REPORT_DIR = '.aiofox/jobs'`（与任务目录相同）。相对路径是相对**抓取进程**的工作目录，所以要在项目目录下启动抓取，或者写绝对路径。两边不一致时，爬虫页会说明设置到了哪里。不要把 `WEB_REPORT_ID` 写进 `settings.py`。详见 [Web UI](./webui.md) 第 4 节。

---

## Q25：`aiofox web` 打开后只有一段文字，说界面尚未构建？

**原因**：
界面是预先构建好、随 aiofox 一起发布的（`aiofox/libs/webui/static/`）。从 PyPI 安装的包带着它，仓库里也提交着它；只有这个目录被删掉，或者改了 `web/` 里的源码却没有重新构建时才会缺。

**解决**：
`/api/` 下的接口不受影响。重新构建需要 Node.js 20.19+ 和 pnpm：在仓库的 `web/` 目录执行 `pnpm install` 和 `pnpm build`，产物写回 `aiofox/libs/webui/static/`。详见 [Web UI](./webui.md) 第 8 节。

---

## Q26：`aiofox web` 的登录页，账号和密码是什么？

**原因**：
界面默认带着一组账号和密码：都是 `aiofox`。打开 <http://127.0.0.1:8090/> 看到的是登录页；账号还是默认的这一组时，表单里已经填好，点「登录」即可。

**解决**：
想换成自己的，在项目的 `settings.py` 里设置 `WEB_USERNAME` 和 `WEB_PASSWORD`（或者启动时用 `-s WEB_PASSWORD=…`）。设了之后忘了，密码就在这个文件里。不想登录，把 `WEB_PASSWORD` 设成空字符串（`WEB_PASSWORD = ''`），这只在监听本机地址时允许；监听别的机器能访问的地址（`--host 0.0.0.0` 等）时，密码不能为空，也不能还是默认的 `aiofox`。详见 [Web UI](./webui.md) 第 5 节。

---

## Q27：装了一个插件包，为什么抓取里没有它？怎么覆盖插件给的设置、关掉它的某个组件？

**原因**：
装上包什么都不变。插件只在一个项目把它点名进 `PLUGINS` 之后才生效：

```python
PLUGINS = {"aiofox_demo.Plugin": 0}
```

**解决**：
在项目的 `settings.py` 里加上这一行（`aiofox plugins` 列出机器上装了哪些插件、各自的插件类在哪），启动日志里会有一行 `Enabled plugins`。插件写的每一样东西都在 `addon` 优先级，低于项目自己的配置，所以在 `settings.py` 里直接写同名设置就是覆盖它：

```python
DEMO_HEADER = "2"                                                    # 插件给的默认值不再生效
DOWNLOADER_MIDDLEWARES = {"aiofox_demo.middlewares.DemoMiddleware": None}   # 不要这个中间件
```

详见[插件](./plugins.md)。

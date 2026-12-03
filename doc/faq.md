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
`aiofox/crawler.py` 第 49 行在启动前会对内存调度器执行检查：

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

**解决**：
- 一次性采集任务：确保 `SPIDER_IDLE = False`；
- Redis 分布式常驻消费：设置 `SPIDER_IDLE = True`。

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
- `httpx`：改用 `proxy=` / `mounts=`、`content=`（bytes）、`AsyncClient(cookies=...)`、`await response.aread()`；
- `aiohttp`：改用 `ssl=False`、在异步方法内惰性创建 `TCPConnector`、`aiohttp.ClientTimeout(total=...)`。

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
- 运行期动态调整：开启 `ADAPTIVE_CONCURRENCY_ENABLED`，中间件通过 `Downloader.set_total_concurrency()` 调整运行中的下载器，各 Slot 并发按比例缩放，不修改已冻结的 `Settings`（见 Q5）。

---

## Q15：`-L WARNING`、`--nolog`、`--logfile` 现在生效吗？

生效。`CrawlerProcess` 启动时会按**最终配置**（项目 `settings.py`、`-s NAME=VALUE`、命令行选项）重新配置 logger：

- `-L LEVEL` / `-s LOG_LEVEL=LEVEL`：控制台与文件日志的级别；
- `--nolog`：等价于 `LOG_ENABLED = False`，移除全部日志处理器；
- `--logfile FILE`：等价于 `LOG_FILE = True` + `LOG_FILENAME = FILE`，日志同时输出到控制台与该文件。

直接创建 `Crawler`（未经 `CrawlerProcess`）的脚本不会触发这次重配置，只会使用导入 `aiofox.utils.log` 时的配置。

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

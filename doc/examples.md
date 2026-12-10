# 实战场景示例手册

本文档整理了 Aiofox 在实际采集任务中的高频场景范例，所有代码均基于当前已实现的 API 编写。

---

## 1. 表单与 JSON POST 请求

分别使用 `FormRequest`（表单 `application/x-www-form-urlencoded`）和 `JsonRequest`（JSON `application/json`）。

> 提示：在内存调度模式下，即便重写了 `start_requests()`，`start_urls` 也应保留非空列表（见 [FAQ 第 3 题](./faq.md)）。

```python
from aiofox import call_grace_instance
from aiofox.http import FormRequest, JsonRequest
from aiofox.spider import Spider


class PostDemoSpider(Spider):
    name = "post_demo"
    custom_settings = {"SPIDER_IDLE": False}
    start_urls = ["https://httpbin.org/post"]

    async def start_requests(self):
        # 1. 表单 POST
        yield call_grace_instance(
            FormRequest,
            url="https://httpbin.org/post",
            formdata={"username": "demo", "page": "1"},
            callback=self.parse_form,
        )

        # 2. JSON POST（带自定义请求头与 Cookie）
        yield call_grace_instance(
            JsonRequest,
            url="https://httpbin.org/post",
            jsondata={"keyword": "aiofox", "limit": 20},
            headers={"X-Trace-Id": "demo-001"},
            cookies={"session": "abc123"},
            callback=self.parse_json,
        )

    async def parse_form(self, response):
        data = await response.json
        yield {"type": "form", "form": data.get("form")}

    async def parse_json(self, response):
        data = await response.json
        yield {"type": "json", "json": data.get("json")}

    async def process_item(self, item):
        self.logger.info("Result: {item}", item=item)


if __name__ == "__main__":
    PostDemoSpider().start()
```

---

## 2. 代理配置（单请求与全局中间件）

### 2.1 单请求指定代理

```python
from aiofox.http import Request
from aiofox.spider import Spider


class ProxySpider(Spider):
    name = "proxy_demo"
    custom_settings = {"SPIDER_IDLE": False}
    start_urls = ["https://httpbin.org/ip"]

    async def start_requests(self):
        # 字符串代理（通用：httpx / aiohttp / requests / curl_cffi 均支持）
        yield Request(
            url="https://httpbin.org/ip",
            meta={"proxy": "http://127.0.0.1:7890"},
            callback=self.parse,
        )

        # 字典代理（HttpxDownloadHandler 会自动转换为 mounts）
        yield Request(
            url="https://httpbin.org/ip",
            meta={
                "proxy": {
                    "http://": "http://127.0.0.1:7890",
                    "https://": "http://127.0.0.1:7890",
                }
            },
            callback=self.parse,
        )

    async def parse(self, response):
        data = await response.json
        self.logger.info("Origin IP: {ip}", ip=data.get("origin"))
```

### 2.2 代理池：自动分配，出错即换

内置的代理池中间件给每个请求分配一个代理，连接出错时立即换一个重试，连续失败的代理暂停使用。在 `settings.py` 里启用：

```python
PROXY_POOL_ENABLED = True
PROXY_LIST = ["127.0.0.1:7890", "127.0.0.1:7891"]   # 也可以用 PROXY_LIST_FILE 或 PROXY_LIST_URL
PROXY_STRATEGY = "round_robin"    # round_robin / random / fastest
PROXY_MAX_FAILURES = 3            # 连续失败几次后暂停
PROXY_BAN_TIME = 300              # 暂停多少秒
```

爬虫里可以按请求控制：

```python
Request(url, meta={"dont_use_proxy": True})                  # 这个请求不用代理
Request(url, meta={"proxy": "http://127.0.0.1:7890"})        # 自己指定，代理池不碰它
```

想按自己的规则分配代理（比如按域名固定），也可以像下面这样写一个中间件，代理池不会改动已经自带 `meta["proxy"]` 的请求：

```python
class RandomProxyMiddleware:
    PROXIES = [
        "http://127.0.0.1:7890",
        "http://127.0.0.1:7891",
    ]

    async def process_request(self, request, spider):
        if "proxy" not in request.meta:
            request.meta["proxy"] = random.choice(self.PROXIES)
        return None
```

```python
DOWNLOADER_MIDDLEWARES = {
    "myproject.middlewares.RandomProxyMiddleware": 400,
}
```

完整的设置表、健康检查和各处理器对代理协议的支持见[代理池](./anti-block.md#1-代理池)。

---

## 3. 状态码检测与异常自动重试中间件

重试已经内置：`aiofox.libs.downloadermiddlewares.retry.RetryMiddleware`（权重 550）默认开启。响应状态码命中 `RETRY_HTTP_CODES`，或下载抛出超时 / 连接类异常时，它按指数退避自动重试，并遵循 429 / 503 响应的 `Retry-After`。一般只需要调整配置：

```python
# settings.py
RETRY_ENABLED = True
RETRY_TIMES = 3                       # 每个请求最多重试 3 次
RETRY_HTTP_CODES = [408, 429, 500, 502, 503, 504, 522, 524]
RETRY_PRIORITY_ADJUST = -1            # 重试请求的优先级调整
RETRY_BACKOFF_BASE = 1.0              # 第 1 次重试前等待 1 秒，之后 2、4、8 … 秒
RETRY_BACKOFF_MAX = 30.0              # 单次等待上限
RETRY_MAX_AFTER = 60.0                # 服务器要求的等待超过该值时放弃
```

重试请求自动带 `dont_filter = True`（不会被去重过滤），已重试次数记录在 `request.meta["retry_times"]`；单个请求可用 `meta["dont_retry"] = True` 关闭重试。详细说明见[配置手册 §2.9](./settings.md)。

内置规则覆盖不到的业务逻辑（例如被 403 拦截后换代理重试）再自己写中间件。此时重新调度的是**同一个 URL**，必须设置 `dont_filter = True`，否则会被去重过滤器丢弃：

```python
import random

PROXIES = ["http://127.0.0.1:7890", "http://127.0.0.1:7891"]


class BlockRetryMiddleware:
    """被 403 拦截时换一个代理再试，最多 2 次（内置重试不处理 403，二者互不冲突）。"""

    MAX_TIMES = 2

    async def process_response(self, request, response, spider):
        retries = request.meta.get("block_retries", 0)
        if response.status != 403 or retries >= self.MAX_TIMES:
            return response
        retry = request.copy()
        retry.meta["block_retries"] = retries + 1
        retry.meta["proxy"] = random.choice(PROXIES)
        retry.dont_filter = True  # 同一个 URL 重新入队，跳过去重
        return retry
```

在 `settings.py` 中注册：

```python
DOWNLOADER_MIDDLEWARES = {
    "myproject.middlewares.BlockRetryMiddleware": 540,
}
```

---

## 4. 自定义 Item Pipeline 数据落盘（JSONL）

### 4.1 优先使用内置导出

JSON Lines / CSV 落盘不需要写 Pipeline：内置的 `FeedExporter` 扩展会把通过全部 Pipeline 的 Item 写入导出目标。

```shell
aiofox crawl quotes -o quotes.jsonl   # 追加写入 JSON Lines（.json / .jsonl / .jl / .ndjson 均为 JSON Lines）
aiofox crawl quotes -O quotes.csv     # 覆盖写入 CSV
```

需要固定字段顺序、按爬虫名或时间命名文件时，在 `settings.py` 中配置 `FEEDS`：

```python
FEEDS = {
    "%(name)s-%(time)s.jsonl": {"format": "jsonlines"},
    "quotes.csv": {"format": "csv", "overwrite": True, "fields": ["text", "author", "tags"]},
}
```

### 4.2 用 `Item` 声明字段

用 `aiofox.item.Item` 代替裸字典，字段名、类型与必填约束在进入 Pipeline 之前就会被校验：

```python
from aiofox.item import Field, Item


class QuoteItem(Item):
    text = Field(py_type=str, required=True)   # 必填：为 None 时抛出 ItemValidationError
    author = Field(py_type=str)
    tags = Field(py_type=list, default=list)   # 每个 Item 独立的可变默认值
```

校验失败的 Item 触发 `item_error`、不会被导出；详见[核心组件指南 §4](./components.md)。

### 4.3 自定义 Pipeline

写入数据库、调用接口等内置导出覆盖不到的场景，仍在项目 `pipelines.py` 中实现 `open_spider` / `process_item` / `close_spider`：

```python
import json
from pathlib import Path
from aiofox.exceptions import DropItem


class JsonLinesPipeline:
    def open_spider(self, spider):
        output_path = Path(f"{spider.name}.jsonl")
        self.file = output_path.open("a", encoding="utf-8")

    async def process_item(self, item, spider):
        if not item.get("text"):
            raise DropItem("Missing required field: text")
        self.file.write(json.dumps(item, ensure_ascii=False) + "\n")
        self.file.flush()
        return item

    def close_spider(self, spider):
        if hasattr(self, "file") and not self.file.closed:
            self.file.close()
```

在 `settings.py` 中启用：

```python
ITEM_PIPELINES = {
    "myproject.pipelines.JsonLinesPipeline": 300,
}
```

---

## 5. Redis 分布式多机采集与外部任务投递

### 5.1 爬虫项目 `settings.py` 配置

```python
SCHEDULER = "aiofox.core.scheduler.redis.RedisScheduler"
REDIS_URI = "redis://:123456@127.0.0.1:6379/1"
QUEUE_KEY = "%(spider)s:requests"

# 分布式消费常驻模式：队列空时不退出，持续等待新任务
SPIDER_IDLE = True

# 调大并发与单批拉取量
CONCURRENT_REQUESTS = 32
CONCURRENT_REQUESTS_PER_DOMAIN = 16
TASK_BEAT_BATCH_SIZE = 100
```

### 5.2 外部生产者脚本投递种子任务

利用 `aiofox.queue.redis.priority_queue` 同步向同一 Redis 队列写入任务字典。每个任务就是一个映射：`url` 必填，`callback` 是目标 Spider 中接收响应的方法名（缺省为 `parse`），其余键（`method`、`headers`、`meta`、`priority` 等）与 `Request` 同名、可省略：

```python
from aiofox.queue.redis import priority_queue

queue = priority_queue(
    key="quotes:requests",       # 即 worker 端 QUEUE_KEY = "%(spider)s:requests" 对爬虫 quotes 展开的结果
    redis_tcp={
        "host": "127.0.0.1",
        "port": 6379,
        # 没有密码的 Redis 也要写这一项（值为 None）：不写的话助手会按自己的默认密码去连
        "password": "123456",
        "db": 1,
    },
)

for page in range(1, 11):
    queue.push(
        {
            "url": f"https://quotes.toscrape.com/page/{page}/",
            "callback": "parse",
            "priority": 10 - page,  # 数值越大越先消费
            "meta": {"page": page},
        }
    )
```

在多台机器上执行 `aiofox crawl quotes`，所有实例会自动共同消费 `quotes:requests` 队列。完整的多进程示例（两个 worker 进程 + 外部投递脚本 + `docker-compose.yml`）见 [§16](#16-多进程共享一个-redis-队列exampleredis_workers)。要让请求固定分给各个节点（每片一个队列），用 `ShardedRedisScheduler`，见 [§17](#17-一个节点负责一片exampleredis_shards)。

---

## 6. 单进程运行多个 Spider

使用 `CrawlerProcess` 可在同一个事件循环中同时调度多个爬虫：

```python
from aiofox.crawler import call_grace_instance
from aiofox.utils.tools import get_project_settings
from spiders.quotes import QuotesSpider
from spiders.news import NewsSpider


def run_multiple():
    process = call_grace_instance("crawler_process", get_project_settings())
    process.crawl(QuotesSpider)
    process.crawl(NewsSpider)
    process.start()


def run_by_directory():
    process = call_grace_instance("crawler_process", get_project_settings())
    # 自动扫描目录并加载名称包含 "quotes" 的爬虫
    process.load_spider(path="./spiders", spider_like="quotes")
    process.start()


if __name__ == "__main__":
    run_multiple()
```

---

## 7. TLS 指纹与 `curl_cffi` 浏览器模拟

### 7.1 开启 `curl_cffi` 浏览器指纹模拟

先安装可选依赖：

```shell
pip install "aiofox[curl_cffi]"
```

在 `settings.py` 中切换下载器并开启 `TLS_CIPHERS`（也可通过环境变量 `AIOFOX_DOWNLOAD_HANDLER` 切换）：

```python
DOWNLOAD_HANDLER = "aiofox.core.downloader.handlers.curl_cffi.CurlCffiDownloadHandler"
TLS_CIPHERS = True
```

开启后，`CurlCffiDownloadHandler` 会自动从内置浏览器指纹列表（Chrome / Edge / Safari）中随机选取 `impersonate` 发起请求；也可以按请求通过 `request.meta["TLS_CIPHERS"] = True` 单独启用。模仿哪个浏览器，请求就带哪个浏览器自己的 `User-Agent` 和 `sec-ch-ua*`（设置 `USER_AGENT` 也不发它），随机换浏览器时 UA 跟着换；要发自己的 UA 见[代理池与反爬检测 §3.1](./anti-block.md#31-ua-与-tls-指纹联动)。

---

## 8. 浏览器 cURL 导入与 Node.js JS 签名调用

### 8.1 从 cURL 快速构造请求

```python
from aiofox.http import Request
from aiofox.utils.curl import curl_to_request_kwargs

curl_cmd = """
curl 'https://quotes.toscrape.com/api/quotes?page=1' \
  -H 'accept: application/json' \
  -H 'user-agent: Mozilla/5.0'
"""

kwargs = curl_to_request_kwargs(curl_cmd)
if "headers" in kwargs:
    kwargs["headers"] = dict(kwargs["headers"])

request = Request(**kwargs, callback=self.parse)
```

### 8.2 调用本地 Node.js 脚本计算签名参数

`aiofox.utils.tools.exec_js_func` 封装了 `PyExecJS`（需额外安装 `PyExecJS` 及本地 `node` 环境）：

```python
from aiofox.utils.tools import exec_js_func

sign = exec_js_func(
    js_file_path="./sign.js",
    func_name="genSign",
    func_params=["payload_str", 1700000000],
    cmd_path="node",
)
```

---

## 9. 抓取 JS 渲染页面（Playwright）

只需给需要执行 JavaScript 的请求加上 `meta["playwright"] = True`，其余请求照常走 HTTP 下载器，两种请求可以在同一个回调里产出 Item：

```python
from aiofox.http import Request
from aiofox.spider import Spider


class JsQuotesSpider(Spider):
    name = "js_quotes"
    start_urls = ["https://quotes.toscrape.com/js/"]  # 内容由页面脚本生成，纯 HTTP 抓到的是空列表

    async def start_requests(self):
        yield Request(self.start_urls[0], meta={"playwright": True})

    async def parse(self, response):
        # response 已是浏览器执行完脚本后的 DOM
        for quote in response.css("div.quote"):
            yield {"text": quote.css("span.text::text").get(),
                   "author": quote.css("small.author::text").get()}
        next_page = response.css("li.next a::attr(href)").get()
        if next_page is not None:
            yield response.follow(next_page, meta={"playwright": True})
```

```shell
pip install "aiofox[playwright]" && playwright install chromium
aiofox runspider js_quotes.py -o quotes.jsonl -L INFO
```

仓库中的完整混合示例 `example/hybrid_quotes.py` 同时抓取静态列表（HTTP）、作者页（HTTP）与 JS 列表（浏览器）并导出 JSONL：共 70 个请求、250 条 Item，作者页的重复链接被去重过滤 50 次。

```shell
aiofox runspider example/hybrid_quotes.py -o quotes.jsonl -L INFO
```

会话隔离（`session_id`）、等待页面渲染（`playwright_wait_for` / `playwright_wait_until`）、资源拦截、并发控制与崩溃恢复见 [Playwright 浏览器渲染](./playwright.md)。

---

## 10. 自动路由到浏览器（无需事先判断哪些页面要 JS）

开启 `AUTO_BROWSER_ENABLED` 后，请求照常先走 HTTP；**响应**表明页面需要 JavaScript 时（URL 命中正则、状态码命中列表、页面里找不到预期选择器，或爬虫的 `needs_browser()` 钩子返回真），中间件自动带 `meta["playwright"] = True` 用浏览器重新请求一次，回调代码无需区分两种来源：

```python
from aiofox.spider import Spider


class AutoJsSpider(Spider):
    name = "auto_js"
    start_urls = ["https://quotes.toscrape.com/js/"]  # 页面内容由脚本生成，纯 HTTP 抓到的是空列表
    custom_settings = {
        "AUTO_BROWSER_ENABLED": True,
        # 页面源码里找不到 div.quote ⇒ 需要 JS 渲染，送浏览器
        "AUTO_BROWSER_MISSING_SELECTORS": ["div.quote"],
    }

    async def parse(self, response):
        for quote in response.css("div.quote"):
            yield {"text": quote.css("span.text::text").get(),
                   "author": quote.css("small.author::text").get()}
```

- 路由后的请求带 `meta["auto_routed"]`（命中的规则名：`url_pattern` / `status_code` / `missing_selectors` / `spider`），**只路由一次**；`needs_browser` 可以是协程函数。
- 统计项 `hybrid/routed` 与 `hybrid/routed/<规则>` 记录路由次数；代价是每个被路由的页面多一次 HTTP 请求。
- 三类规则（`AUTO_BROWSER_URL_PATTERNS` / `AUTO_BROWSER_STATUS_CODES` / `AUTO_BROWSER_MISSING_SELECTORS`）可任意组合，详见[内置中间件与缓存 §2](./middlewares.md)。

仓库中的完整示例 [`example/auto_routing_quotes.py`](../example/auto_routing_quotes.py) 同时抓取 quotes.toscrape.com 的 HTML 列表与 `/js/` 列表，由选择器规则自动把 JS 页面送进浏览器渲染，并为每个浏览器页面保存整页截图：

```shell
pip install "aiofox[playwright]" && playwright install chromium
aiofox runspider example/auto_routing_quotes.py -o auto_quotes.jsonl -L INFO
```

运行后 `auto_quotes.jsonl` 同时含 HTML 页与 JS 页的条目，`rendered_by` 字段标明每条来自 `http` 还是 `browser`；`screenshots/` 目录下是浏览器渲染页面的整页截图。

---

## 11. HTTP 缓存：反复调试解析器不再重复请求站点

开发解析器时开缓存，第二次请求同一个 URL 直接读磁盘，不再打到站点：

```python
# settings.py 或 custom_settings
HTTPCACHE_ENABLED = True       # 缓存目录 HTTPCACHE_DIR（默认 httpcache/），按爬虫名分子目录
HTTPCACHE_EXPIRATION_SECS = 0  # 0 = 永不过期；>0 时超过该秒数的缓存重新下载并覆盖
```

- 缓存命中的响应带 `cached` 标志（未过期时再加 `fresh`），统计项 `httpcache/hit` / `miss` / `store`；
- 按请求控制：`meta["dont_cache"] = True` 不缓存；`meta["cache_key"]` 自定义缓存键，同一 URL 的不同变体分开缓存；
- 浏览器渲染结果同样会被缓存（渲染后的页面与原始 HTML 各存一份），截图不缓存。

详见[内置中间件与缓存 §7](./middlewares.md)。

---

## 12. 文件与图片管道

`FilesPipeline` / `ImagesPipeline` 下载 Item 里列出的文件，按内容 SHA-1 命名存储：相同内容只存一份，同一 URL 一次抓取里只下载一次。Item 类要事先声明「待下载 URL」与「结果」两个字段（`Item` 只接受声明过的字段，结果字段必须事先声明）：

```python
from aiofox.item import Field, Item
from aiofox.spider import Spider


class PaperItem(Item):
    title = Field(py_type=str, required=True)
    file_urls = Field(py_type=list, default=list)   # FILES_URLS_FIELD（默认名）
    files = Field(py_type=list, default=list)       # FILES_RESULT_FIELD（默认名）


class PaperSpider(Spider):
    name = "paper"
    start_urls = ["https://example.com/papers/"]
    custom_settings = {
        "FILES_STORE": "files",
        "ITEM_PIPELINES": {"aiofox.libs.pipelines.FilesPipeline": 1},
    }

    async def parse(self, response):
        for href in response.css("a[href$='.pdf']::attr(href)").getall():
            yield PaperItem(title=href.rsplit("/", 1)[-1],
                            file_urls=[response.urljoin(href)])
```

每个下载完成的文件在 `files` 字段里得到一条记录：`url`、`path`（相对 `FILES_STORE`，形如 `9b/2f/9b2f…e10.pdf`）、`checksum`（内容 SHA-1）、`status`（`downloaded`，或文件已存在时的 `uptodate`）。下载经由引擎（`engine.download`），重试、`DEFAULT_HEADERS`、Cookie、HTTP 缓存等下载器中间件照常生效。

图片管道 `ImagesPipeline` 用法相同（`IMAGES_STORE` 与 `image_urls` / `images` 字段），按文件魔数校验图片；装了 Pillow（`pip install "aiofox[images]"`）后还能生成缩略图（`IMAGES_THUMBS`）与过滤小图（`IMAGES_MIN_WIDTH` / `IMAGES_MIN_HEIGHT`）。定制钩子与全部设置见[文件与图片管道](./pipelines.md)。

---

## 13. 断点续爬：中断后从断点继续

`Ctrl+C`（或 SIGTERM）走正常关闭流程：在途请求放回调度器，日志与统计的 `finish_reason` 为 `shutdown`，抓取状态写入 `JOBDIR`；下次用同一个 `JOBDIR` 启动即从断点继续，不再从头抓：

```python
from aiofox.spider import Spider


class ResumableQuotesSpider(Spider):
    name = "resumable_quotes"
    start_urls = ["https://quotes.toscrape.com/"]
    custom_settings = {"JOBDIR": "crawl-state/resumable_quotes"}

    async def parse(self, response):
        for quote in response.css("div.quote"):
            yield {"text": quote.css("span.text::text").get(),
                   "author": quote.css("small.author::text").get()}
        next_page = response.css("li.next a::attr(href)").get()
        if next_page is not None:
            yield response.follow(next_page)
```

```shell
aiofox runspider resumable_quotes.py   # Ctrl+C 中断，crawl-state/resumable_quotes/ 下出现状态文件
aiofox runspider resumable_quotes.py   # 日志出现 Resuming crawl from crawl-state/resumable_quotes: …
```

- 状态每 `JOBDIR_SAVE_INTERVAL`（默认 30 秒）快照一次；正常跑完（`finish_reason == "finished"`）自动清空，`shutdown` 或进程被杀则保留；
- 回调必须是爬虫方法（lambda 回调的请求无法保存，日志给 `Cannot save request …` 警告）；`meta` 里只能放可 pickle 的对象；
- 续爬会跳过 `start_requests()`：队列与指纹被恢复，种子要么在队列里要么已抓过；Item 不去重，下游按业务主键处理。

Redis 多 worker 模式的确认与在途回收（worker 被强杀不丢单）见[§5 Redis 分布式多机采集](#5-redis-分布式多机采集与外部任务投递)与[断点续爬与 Redis](./persistence.md)。

---

## 14. 登录：带 CSRF 令牌的表单

完整示例：[`example/login_quotes.py`](../example/login_quotes.py)，对 quotes.toscrape.com 的演示登录实跑通过。

登录页的表单里有一个隐藏的 `csrf_token`，每次都不一样：先请求登录页取出令牌，再用 `FormRequest` 把表单提交回去。登录成功后站点回一个 302 并设置会话 Cookie，之后的请求都要带着它，所以要打开 `COOKIES_ENABLED`（默认关闭）：

```python
from aiofox.http import FormRequest
from aiofox.spider import Spider

LOGIN = "https://quotes.toscrape.com/login"


class LoginQuotesSpider(Spider):
    name = "login_quotes"
    start_urls = [LOGIN]
    custom_settings = {"COOKIES_ENABLED": True}

    async def parse(self, response):
        """登录页：填好表单提交回去。"""
        yield FormRequest(
            LOGIN,
            formdata={
                "csrf_token": response.css('input[name="csrf_token"]::attr(value)').get(),
                "username": "aiofox",
                "password": "anything: the demo site takes every password",
            },
            callback=self.after_login,
        )

    async def after_login(self, response):
        """登录后站点把用户送到的第一页名言。"""
        if not response.css('a[href="/logout"]'):
            # 回来的是表单而不是页面：站点拒绝了这次登录
            self.logger.warning("The login did not take: {url}", url=response.url)
            return
        async for output in self.parse_quotes(response):
            yield output
```

`parse_quotes` 解析名言并跟随翻页，写法与 [`example/single_quotes.py`](../example/single_quotes.py) 相同。

- 302 上设置的会话 Cookie 会进 Cookie 罐，不管重定向由 HTTP 库自己跟随（默认）还是由 `RedirectMiddleware` 跟随，见[内置中间件与缓存 §5](./middlewares.md#5-cookie)。
- 同一个爬虫里既有登录态的请求又有匿名请求时，用 `meta["cookiejar"]` 分罐。

---

## 15. 抓取 JSON 接口（AJAX 翻页）

完整示例：[`example/ajax_quotes.py`](../example/ajax_quotes.py)。

页面的数据往往来自一个 JSON 接口。直接请求接口、用 `await response.json` 读结果，解析就不依赖页面标记，翻页信息也在返回的 JSON 里：

```python
from aiofox.http import Request
from aiofox.spider import Spider

API = "https://quotes.toscrape.com/api/quotes"


class AjaxQuotesSpider(Spider):
    name = "ajax_quotes"
    # 内存调度器要求 start_urls 非空，即使下面的 start_requests() 自己构造请求（见 FAQ 第 3 题）
    start_urls = [f"{API}?page=1"]

    async def start_requests(self):
        for url in self.start_urls:
            yield Request(url, headers={"Accept": "application/json"}, callback=self.parse)

    async def parse(self, response):
        data = await response.json
        for quote in data["quotes"]:
            yield {"text": quote["text"], "author": quote["author"]["name"], "tags": quote["tags"]}
        if data.get("has_next"):
            yield Request(f"{API}?page={data['page'] + 1}", callback=self.parse)
```

---

## 16. 多进程共享一个 Redis 队列：`example/redis_workers/`

完整示例：[`example/redis_workers/`](../example/redis_workers)，两个脚本：`quotes_worker.py` 是爬虫，每个 worker 进程跑一份；`feeder.py` 往队列里投递种子请求，不依赖任何爬虫进程。

```shell
# 每个终端一个 worker
REDIS_URI=redis://127.0.0.1:6379/0 aiofox runspider example/redis_workers/quotes_worker.py -L INFO

# 投递 10 页种子
REDIS_URI=redis://127.0.0.1:6379/0 python example/redis_workers/feeder.py 10
```

- 爬虫的 `start_urls` 是空的，请求全部来自队列；`custom_settings` 里指定 `RedisScheduler`、`REDIS_URI`、`QUEUE_KEY`，以及 `RedisDupeFilter`：去重指纹也共享，同一个作者页只抓一次，不管是哪个 worker 先排到它。
- `SPIDER_IDLE = False`（默认）时，队列空了、别的 worker 也没有在途请求之后 worker 自己退出；设为 `True` 则常驻等待新任务。
- `DUPEFILTER_TIMEOUT` 让指纹一小时后过期，示例可以反复运行。
- `deploy/docker-compose.yml` 起一个 Redis 和常驻的 worker（`SPIDER_IDLE=True`），在宿主机上运行 `feeder.py` 投递即可；加 `--scale worker=3` 多起几个，共用同一个队列。

---

## 17. 一个节点负责一片：`example/redis_shards/`

第 16 节的 worker 是「谁空闲谁取」。要让请求固定分给各个节点——比如一个站点始终由一台机器抓——用 `ShardedRedisScheduler`：Redis 里每一片一个队列，每个节点只取自己那一片，发现的请求按同一个哈希送进它该去的队列。

完整示例：[`example/redis_shards/`](../example/redis_shards)，`quotes_shard.py` 是每个节点运行的爬虫，`feeder.py` 从外部往各片的队列投递。

```shell
# 每个终端一个节点，各给一个编号
SHARD_ID=0 REDIS_URI=redis://127.0.0.1:6379/0 aiofox runspider example/redis_shards/quotes_shard.py -L INFO
SHARD_ID=1 REDIS_URI=redis://127.0.0.1:6379/0 aiofox runspider example/redis_shards/quotes_shard.py -L INFO
SHARD_ID=2 REDIS_URI=redis://127.0.0.1:6379/0 aiofox runspider example/redis_shards/quotes_shard.py -L INFO

# 看各节点的进度
aiofox nodes sharded_quotes -s REDIS_URI=redis://127.0.0.1:6379/0 --watch

# 节点以 -s SPIDER_IDLE=True 常驻时，由 feeder.py 从外部往各片的队列投递种子
REDIS_URI=redis://127.0.0.1:6379/0 python example/redis_shards/feeder.py 10
```

- 爬虫的 `custom_settings` 里指定 `ShardedRedisScheduler`、`SHARD_COUNT`、`SHARD_BY` 和 `RedisDupeFilter`。示例站点只有一个主机，按域名分片会整个落在一片上，所以示例按请求分片，三片都有活干。
- `SHARD_ID`、`SHARD_COUNT`、`REDIS_URI` 取自环境变量，三个终端跑的是同一个文件；也可以在命令行上用 `-s SHARD_ID=1` 给出，命令行优先于爬虫里的设置。
- 三个节点都从第一页出发，这一页一轮只入队一次，由第一个取到它的节点抓；全部抓完后各自退出（站点 60 页，三个节点分别抓到 17、21、22 页），`aiofox nodes` 里能看到每个节点抓了多少。
- `deploy/docker-compose.shards.yml` 起一个 Redis 和三个分片节点（`docker compose -f deploy/docker-compose.shards.yml up --build`）。

分片规则、结束判定、节点状态与注意事项见[分布式分片与节点状态](./distributed.md)。

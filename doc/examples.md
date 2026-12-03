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

### 2.2 通过下载器中间件批量轮换代理

在项目 `middlewares.py` 中编写：

```python
import random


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

在 `settings.py` 中启用：

```python
DOWNLOADER_MIDDLEWARES = {
    "myproject.middlewares.RandomProxyMiddleware": 400,
}
```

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

利用 `aiofox.queue.redis._queue.priority_queue` 同步向同一 Redis 队列写入任务字典（`callback` 必须填写目标 Spider 中的实例方法名）：

```python
from aiofox.queue.redis import priority_queue

queue = priority_queue(
    key="quotes:requests",
    redis_tcp={
        "host": "127.0.0.1",
        "port": 6379,
        "password": "123456",
        "db": 1,
    },
)

for page in range(1, 11):
    queue.push(
        {
            "url": f"https://quotes.toscrape.com/page/{page}/",
            "callback": "parse",
            "method": "GET",
            "priority": 10 - page,  # 数值越大越先消费
            "meta": {"page": page},
        }
    )
```

在多台机器上执行 `aiofox crawl quotes`，所有实例会自动共同消费 `quotes:requests` 队列。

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

开启后，`CurlCffiDownloadHandler` 会自动从内置浏览器指纹列表（Chrome / Edge / Safari）中随机选取 `impersonate` 发起请求；也可以按请求通过 `request.meta["TLS_CIPHERS"] = True` 单独启用。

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

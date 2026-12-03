# 实战场景示例手册

本文档整理了 Aiofox 在实际采集任务中的高频场景范例，所有代码均基于当前已实现的 API 编写。

---

## 1. 表单与 JSON POST 请求

分别使用 `FormRequest`（表单 `application/x-www-form-urlencoded`）和 `JsonRequest`（JSON `application/json`）。

> 提示：在内存调度模式下，即便重写了 `start_requests()`，`start_urls` 也应保留非空列表（见 [FAQ 第 3 题](./faq.md#q3-重写了-start_requests-后为什么内存模式报-crawler-not-found-task-exists-in-spiderstart_urls)）。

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

通过返回修改后的 `Request` 即可让引擎将请求重新送回调度队列；配合 `meta["retry_times"]` 限制最大重试次数：

```python
import asyncio
from aiofox.exceptions import ConnectionError, TimeoutError


class RetryMiddleware:
    RETRY_HTTP_CODES = {429, 500, 502, 503, 504}
    MAX_RETRY_TIMES = 3

    async def _retry(self, request, reason, spider):
        retries = request.meta.get("retry_times", 0) + 1
        if retries <= self.MAX_RETRY_TIMES:
            spider.logger.warning(
                "Retrying {url} ({n}/{m}) due to {reason}",
                url=request.url,
                n=retries,
                m=self.MAX_RETRY_TIMES,
                reason=reason,
            )
            await asyncio.sleep(min(2 ** retries, 10))
            retry_req = request.copy()
            retry_req.meta["retry_times"] = retries
            retry_req.dont_filter = True
            return retry_req
        spider.logger.error("Gave up retrying {url} after {m} tries", url=request.url, m=self.MAX_RETRY_TIMES)
        return None

    async def process_response(self, request, response, spider):
        if response.status in self.RETRY_HTTP_CODES:
            retry_req = await self._retry(request, f"HTTP {response.status}", spider)
            if retry_req is not None:
                return retry_req
        return response

    async def process_exception(self, request, exception, spider):
        if isinstance(exception, (TimeoutError, ConnectionError)):
            return await self._retry(request, type(exception).__name__, spider)
        return None
```

在 `settings.py` 中注册：

```python
DOWNLOADER_MIDDLEWARES = {
    "myproject.middlewares.RetryMiddleware": 550,
}
```

---

## 4. 自定义 Item Pipeline 数据落盘（JSONL）

在项目 `pipelines.py` 中实现 `open_spider` / `process_item` / `close_spider`：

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

# Aiofox

一个强大的、高性能的异步 Web 爬取和抓取框架，基于 Python 的 asyncio 生态系统构建。

[英文](../README.md) | 中文

## 概述

Aiofox 是一个快速的高级 Web 爬取和抓取框架，用于抓取网站并从页面提取结构化数据。本项目 fork 自 [ihandmine/aioscpy](https://github.com/ihandmine/aioscpy)，受到 Scrapy 和 scrapy_redis 的启发，并面向异步编程生态构建。

### 主要特点

- **完全异步**：基于 Python 的 asyncio，实现高性能并发操作
- **Scrapy 风格的 API**：为来自 Scrapy 的用户提供熟悉的 API
- **分布式爬取**：支持使用 Redis 进行分布式爬取
- **多种 HTTP 后端**：支持 aiohttp、httpx、requests、pyhttpx 和 curl_cffi
- **动态变量注入**：强大的依赖注入系统
- **灵活的中间件系统**：可定制的请求/响应处理管道
- **强大的数据处理**：用于处理爬取数据的管道

## 系统要求

- Python 3.12+
- 支持 Linux、Windows、macOS、BSD

## 安装

### 基本安装

```shell
pip install aiofox
```

### 安装所有依赖

```shell
pip install aiofox[all]
```

### 安装特定 HTTP 后端

```shell
pip install aiofox[aiohttp,httpx]
```

### 从 GitHub 安装最新版本

```shell
pip install git+https://github.com/izetaiota/aiofox
```

## 快速开始

### 创建新项目

```shell
aiofox startproject myproject
cd myproject
```

### 创建爬虫

```shell
aiofox genspider myspider
```

这将在 `spiders` 目录中创建一个基本爬虫：

```text
.
├── __init__.py
├── aiofox.cfg
├── middlewares.py
├── pipelines.py
├── settings.py
├── spiders
│   ├── __init__.py
│   └── myspider.py
└── start.py
```

### 示例爬虫

```python
from aiofox.spider import Spider


class QuotesSpider(Spider):
    name = 'quotes'
    custom_settings = {
        "SPIDER_IDLE": False
    }
    start_urls = [
        'https://quotes.toscrape.com/tag/humor/',
    ]

    async def parse(self, response):
        for quote in response.css('div.quote'):
            yield {
                'author': quote.xpath('span/small/text()').get(),
                'text': quote.css('span.text::text').get(),
            }

        next_page = response.css('li.next a::attr("href")').get()
        if next_page is not None:
            yield response.follow(next_page, self.parse)
```

### 创建单个爬虫脚本

```shell
aiofox onespider single_quotes
```

### 高级爬虫示例

```python
from aiofox.spider import Spider
from anti_header import Header
from pprint import pprint, pformat


class SingleQuotesSpider(Spider):
    name = 'single_quotes'
    custom_settings = {
        "SPIDER_IDLE": False
    }
    start_urls = [
        'https://quotes.toscrape.com/',
    ]

    async def process_request(self, request):
        request.headers = Header(url=request.url, platform='windows', connection=True).random
        return request

    async def process_response(self, request, response):
        if response.status in [404, 503]:
            return request
        return response

    async def process_exception(self, request, exc):
        raise exc

    async def parse(self, response):
        for quote in response.css('div.quote'):
            yield {
                'author': quote.xpath('span/small/text()').get(),
                'text': quote.css('span.text::text').get(),
            }

        next_page = response.css('li.next a::attr("href")').get()
        if next_page is not None:
            yield response.follow(next_page, callback=self.parse)

    async def process_item(self, item):
        self.logger.info("{item}", **{'item': pformat(item)})


if __name__ == '__main__':
    quotes = SingleQuotesSpider()
    quotes.start()
```

### 运行爬虫

```shell
# 从项目中运行爬虫
aiofox crawl quotes

# 运行单个爬虫脚本
aiofox runspider quotes.py
```

### 从代码中运行

```python
from aiofox.crawler import call_grace_instance
from aiofox.utils.tools import get_project_settings

# 方法1：从目录中加载所有爬虫
def load_spiders_from_directory():
    process = call_grace_instance("crawler_process", get_project_settings())
    process.load_spider(path='./spiders')
    process.start()

# 方法2：按名称运行特定爬虫
def run_specific_spider():
    process = call_grace_instance("crawler_process", get_project_settings())
    process.crawl('myspider')
    process.start()

if __name__ == '__main__':
    run_specific_spider()
```

## 配置

Aiofox 可以通过项目中的 `settings.py` 文件进行配置。以下是最重要的设置：

### 并发设置

```python
# 最大并发处理项目数
CONCURRENT_ITEMS = 100

# 最大并发请求数
CONCURRENT_REQUESTS = 16

# 每个域名的最大并发请求数
CONCURRENT_REQUESTS_PER_DOMAIN = 8

# 每个IP的最大并发请求数
CONCURRENT_REQUESTS_PER_IP = 0
```

### 下载设置

```python
# 请求间的延迟（秒）
DOWNLOAD_DELAY = 0

# 请求超时时间（秒）
DOWNLOAD_TIMEOUT = 20

# 是否随机化下载延迟
RANDOMIZE_DOWNLOAD_DELAY = True

# 使用的HTTP后端
DOWNLOAD_HANDLER = "aiofox.core.downloader.handlers.httpx.HttpxDownloadHandler"
# 其他选项：
# DOWNLOAD_HANDLER = "aiofox.core.downloader.handlers.aiohttp.AioHttpDownloadHandler"
# DOWNLOAD_HANDLER = "aiofox.core.downloader.handlers.requests.RequestsDownloadHandler"
```

### 调度器设置

```python
# 使用的调度器（基于内存或Redis）
SCHEDULER = "aiofox.core.scheduler.memory.MemoryScheduler"
# 分布式爬取：
# SCHEDULER = "aiofox.core.scheduler.redis.RedisScheduler"

# Redis连接设置（用于Redis调度器）
REDIS_URI = "redis://localhost:6379"
QUEUE_KEY = "%(spider)s:queue"
```

## 响应 API

Aiofox 提供了丰富的 API 来处理响应：

### 提取数据

```python
# 使用CSS选择器
title = response.css('title::text').get()
all_links = response.css('a::attr(href)').getall()

# 使用XPath
title = response.xpath('//title/text()').get()
all_links = response.xpath('//a/@href').getall()
```

### 跟踪链接

```python
# 跟踪链接
yield response.follow('next-page.html', self.parse)

# 使用回调跟踪链接
yield response.follow('details.html', self.parse_details)

# 跟踪所有匹配的CSS选择器的链接
yield from response.follow_all(css='a.product::attr(href)', callback=self.parse_product)
```

## 更多命令

```shell
aiofox -h
```

## 分布式爬取

要启用基于 Redis 的分布式爬取：

1. 在设置中配置 Redis：

```python
SCHEDULER = "aiofox.core.scheduler.redis.RedisScheduler"
REDIS_URI = "redis://localhost:6379"
QUEUE_KEY = "%(spider)s:queue"
```

2. 在不同的机器上运行多个爬虫实例，全部连接到同一个 Redis 服务器。

## 贡献

请通过创建 issue 向项目所有者提交您的建议。

## 感谢

- [aioscpy](https://github.com/ihandmine/aioscpy)（本项目的上游来源）
- [aiohttp](https://github.com/aio-libs/aiohttp/)
- [scrapy](https://github.com/scrapy/scrapy)
- [loguru](https://github.com/Delgan/loguru)
- [httpx](https://github.com/encode/httpx)

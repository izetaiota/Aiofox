# 🦊 Aiofox

> 机敏潜行，善越屏障。

Aiofox 是基于 [aioscpy](https://github.com/ihandmine/aioscpy) 二次扩展的异步爬虫引擎，保留 Scrapy 风格开发范式，原生支持 HTTP（`aiohttp`）+ Playwright 浏览器混合采集，内置开箱即用的反爬组件。

## ✨ 核心特性与扩展能力

1. **兼容 aioscpy 原有语法**
   - Spider / Item / Pipeline / Middleware / Settings 全部兼容，存量爬虫代码基本无需改动。
   - 原有 Redis 分布式调度逻辑完全复用。
   - 纯 HTTP 爬虫迁移后性能无损耗，浏览器能力默认关闭。
2. **HTTP + Playwright 混合采集**
   - 单 Spider 内自由切换请求模式，通过 `meta["playwright"] = True` 按需开启浏览器渲染。
   - 支持页面点击、滚动、等待元素、截图等交互操作。
   - 内置上下文池复用，降低浏览器频繁启停带来的内存开销。
3. **内置反爬工具箱**（所有组件均为可选开启，默认不加载）
   - **UA / 请求头轮换**：随机切换 User-Agent 与常见浏览器请求头。
   - **TLS JA3 指纹伪装**：仅作用于 HTTP（`aiohttp`）链路。
   - **代理池**：支持 `http` / `https` / `socks5`，自带健康检测与失败自动剔除。
   - **会话隔离池**：独立 Cookie、指纹、代理绑定，维持会话连贯性。
   - **智能重试与流控**：支持智能重试、随机延迟与指数退避策略。
4. **统一中间件体系**
   - HTTP 链路与浏览器链路可独立配置中间件，共用一套调度、限速与异常捕获能力。
5. **底层全异步架构**
   - 基于 Python `asyncio`，支持多 HTTP 后端（`aiohttp`、`httpx`、`requests`、`pyhttpx`、`curl_cffi`）、动态变量注入与灵活的数据处理管道。

## 📦 环境要求与安装

- Python 3.12+
- 支持 Linux、Windows、macOS、BSD

### 安装方式

```shell
# 基本安装
pip install aiofox

# 安装所有可选依赖
pip install aiofox[all]

# 安装指定 HTTP 后端
pip install aiofox[aiohttp,httpx]

# 从 GitHub 安装最新版本
pip install git+https://github.com/izetaiota/aiofox
```

### 从源码安装

```shell
git clone https://github.com/izetaiota/aiofox.git
cd aiofox
pip install -e .
```

### 安装可选浏览器依赖（Playwright 混合采集）

如需开启 Playwright 浏览器渲染，请额外安装 Playwright 及浏览器驱动：

```shell
pip install playwright
playwright install chromium
```

## 🚀 快速开始

### 创建项目与爬虫

```shell
# 创建新项目
aiofox startproject myproject
cd myproject

# 创建基础爬虫
aiofox genspider myspider

# 或创建单文件爬虫脚本
aiofox onespider single_quotes
```

### 示例 1：纯 HTTP 爬虫（兼容 aioscpy 原有写法）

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

### 示例 2：HTTP + Playwright 混合采集

在同一 Spider 内，默认请求走轻量 HTTP 链路，需要 JS 渲染或交互的页面通过 `meta["playwright"] = True` 按需切换为浏览器链路：

```python
from aiofox.http import Request
from aiofox.spider import Spider


class HybridSpider(Spider):
    name = 'hybrid_demo'
    custom_settings = {
        "SPIDER_IDLE": False
    }

    async def start_requests(self):
        # 普通 HTTP 请求（默认关闭浏览器渲染）
        yield Request(
            url='https://example.com/list',
            callback=self.parse_list,
        )

    async def parse_list(self, response):
        for detail_url in response.css('a.detail::attr(href)').getall():
            # 按需启用 Playwright 浏览器渲染，并等待目标元素出现
            yield response.follow(
                detail_url,
                callback=self.parse_detail,
                meta={
                    "playwright": True,
                    "playwright_wait": ".content-loaded",
                    "playwright_wait_type": "selector",
                    "playwright_timeout": 15000,
                },
            )

    async def parse_detail(self, response):
        yield {
            "url": response.url,
            "title": response.css("h1::text").get(),
        }
```

### 运行爬虫

```shell
# 在项目中运行爬虫
aiofox crawl quotes

# 运行单文件爬虫脚本
aiofox runspider quotes.py

# 查看更多 CLI 命令
aiofox -h
```

### 通过 Python 代码启动

```python
from aiofox.crawler import call_grace_instance
from aiofox.utils.tools import get_project_settings


def load_spiders_from_directory():
    process = call_grace_instance("crawler_process", get_project_settings())
    process.load_spider(path='./spiders')
    process.start()


def run_specific_spider():
    process = call_grace_instance("crawler_process", get_project_settings())
    process.crawl('myspider')
    process.start()


if __name__ == '__main__':
    run_specific_spider()
```

## 📌 Request Meta 扩展参数汇总

| 参数 | 类型 | 说明 |
|---|---|---|
| `playwright` | `bool` | `True` 时该请求走 Playwright 浏览器渲染 |
| `playwright_wait` | `str` | 等待 CSS 选择器 |
| `playwright_wait_type` | `str` | 等待模式：`selector` / `load` / `domcontentloaded` |
| `playwright_timeout` | `int` | 浏览器超时时间（ms） |
| `playwright_screenshot` | `bool` | 是否截图 |
| `playwright_screenshot_path` | `str` | 截图保存路径 |
| `playwright_proxy` | `str` | 当前请求单独指定代理 |
| `playwright_cookies` | `list` | 自定义浏览器 Cookie |
| `playwright_page_action` | `callable` | 页面自定义交互函数 |
| `session_id` | `str` | 会话 ID，绑定独立会话上下文 |
| `proxy` | `str` | HTTP 请求单独指定代理 |

## ⚙️ 基础配置与分布式爬取

可在项目 `settings.py` 或 Spider 的 `custom_settings` 中配置运行参数：

### 并发与下载配置

```python
# 并发配置
CONCURRENT_ITEMS = 100
CONCURRENT_REQUESTS = 16
CONCURRENT_REQUESTS_PER_DOMAIN = 8
CONCURRENT_REQUESTS_PER_IP = 0

# 下载延迟与超时
DOWNLOAD_DELAY = 0
DOWNLOAD_TIMEOUT = 20
RANDOMIZE_DOWNLOAD_DELAY = True

# HTTP 下载器后端
DOWNLOAD_HANDLER = "aiofox.core.downloader.handlers.aiohttp.AioHttpDownloadHandler"
# 其他可选后端：
# DOWNLOAD_HANDLER = "aiofox.core.downloader.handlers.httpx.HttpxDownloadHandler"
# DOWNLOAD_HANDLER = "aiofox.core.downloader.handlers.requests.RequestsDownloadHandler"
```

### Redis 分布式爬取

```python
# 调度器（默认内存调度，分布式切换为 RedisScheduler）
SCHEDULER = "aiofox.core.scheduler.redis.RedisScheduler"

# Redis 连接配置
REDIS_URI = "redis://localhost:6379"
QUEUE_KEY = "%(spider)s:requests"
```

在多台机器上运行同一爬虫实例并指向同一 Redis 服务，即可实现分布式采集。

### 响应解析 API

```python
# CSS 选择器
title = response.css('title::text').get()
all_links = response.css('a::attr(href)').getall()

# XPath
title = response.xpath('//title/text()').get()
all_links = response.xpath('//a/@href').getall()

# 跟踪链接
yield response.follow('next-page.html', self.parse)
yield from response.follow_all(css='a.product::attr(href)', callback=self.parse_product)
```

## 📖 配套文档

配套文档统一放置在 `docs/` 目录，补齐原生 aioscpy 缺失的迁移、浏览器渲染与反爬说明：

- **[`docs/migrate-from-aioscpy.md`](./docs/migrate-from-aioscpy.md) — 从 aioscpy 迁移指南**
  - 兼容清单、新增 `meta` 参数、边界不兼容说明
  - 迁移步骤、aioscpy 与 Aiofox 对比表、迁移常见 FAQ
  - > 重点：纯 HTTP 爬虫迁移后性能无损耗，浏览器能力默认关闭。
- **[`docs/playwright.md`](./docs/playwright.md) — Playwright 浏览器渲染使用文档**
  - 全局 Settings 配置项与 `meta` 运行时参数（等待元素、截图、单请求代理、自定义页面动作）
  - 上下文池原理、调试方式、浏览器使用注意事项
  - > 支持页面点击、滚动、等待元素等交互操作。
- **[`docs/anti-block.md`](./docs/anti-block.md) — 反爬组件使用文档**
  - UA / Header 轮换配置与 TLS 指纹伪装配置
  - 代理池配置、健康检测规则与会话隔离池使用方式
  - 智能重试、限流、随机延迟配置
  - > 所有组件均为可选开启，默认不加载。

### 📋 后续文档规划

- `docs/settings.md`：全部配置汇总（原生 aioscpy + Aiofox 扩展配置）
- `docs/examples.md`：场景示例（Cloudflare、登录、滚动加载、分页）
- `docs/faq.md`：高频问题与踩坑解决方案

## 🧪 测试建议

1. 优先跑原有纯 HTTP 爬虫，验证迁移兼容性；
2. 再单独测试 Playwright 渲染与页面交互；
3. 最后测试代理池、会话隔离、指纹轮换等反爬组件。

## ⚠️ 重要约束与风险提示

1. 浏览器链路不经过普通 HTTP 下载中间件，UA、指纹等配置请使用 Playwright 独立配置；
2. Playwright 资源开销更高，并发不宜设置过大；
3. 反爬组件仅提升采集成功率，无法保证绕过所有风控；
4. 本项目仅用于合法公开数据采集，请遵守目标网站 `robots.txt` 及相关法律法规。

## 🤝 贡献与致谢

欢迎通过提交 Issue 或 Pull Request 参与改进。

感谢以下优秀开源项目：

- [aioscpy](https://github.com/ihandmine/aioscpy)
- [aiohttp](https://github.com/aio-libs/aiohttp/)
- [Playwright](https://playwright.dev/python/)
- [Scrapy](https://github.com/scrapy/scrapy)
- [loguru](https://github.com/Delgan/loguru)
- [httpx](https://github.com/encode/httpx)

## License

[MIT](./LICENSE)

<p align="center">
  <img src="./doc/images/aiofox-logo.svg" alt="AIOFOX - Hybrid HTTP & Playwright Scraping Framework" width="100%">
</p>

<p align="center">
  <strong>English</strong> • <a href="./doc/README_ZH.md">中文文档</a> • <a href="./CHANGELOG.md">Changelog</a> • <a href="./LICENSE">MIT License</a>
</p>

**Aiofox** is a fast, high-level asynchronous web crawling and scraping framework built on **Python 3.12+ asyncio**. Derived from [aioscpy](https://github.com/ihandmine/aioscpy), it keeps the Scrapy-style developer experience while modernizing the engine, HTTP backends, packaging, and distributed scheduling for the current Python ecosystem.

> **Status:** Playwright hybrid rendering and the built-in anti-block toolkit are on the roadmap and **not yet available** in `v0.1.0`. See [Roadmap](#-roadmap) below.

## ✨ Features

### Available Now (v0.1.0)

- **Scrapy-style API, fully asyncio-native** — `Spider`, `Request` / `FormRequest` / `JsonRequest`, `TextResponse` (CSS / XPath / `follow` / `follow_all` / `await response.json`), downloader middlewares, item pipelines, extensions, 15 signals, and priority-aware `Settings`.
- **5 pluggable HTTP backends** — `httpx` (default), `aiohttp`, `requests`, `curl_cffi`, and `pyhttpx`, switched with a single `DOWNLOAD_HANDLER` setting.
- **Distributed crawling with Redis** — `RedisScheduler` backed by `redis.asyncio` sorted-set priority queues, plus a synchronous producer queue for external task feeders.
- **Adaptive concurrency & backpressure** — optional `AdaptiveConcurrencyMiddleware` that tunes concurrency from response latency, plus downloader/scraper backpressure and heartbeat-driven garbage collection.
- **Proxy & TLS control per request** — `meta["proxy"]`, random TLS cipher suites, and browser impersonation via `curl_cffi` (`TLS_CIPHERS`).
- **Lightweight dependency injection & loguru logging** — automatic `self.di` / `self.logger` injection, console Unicode icon auto-detection, and file log rotation.

### 🚧 Roadmap

- **Hybrid HTTP + Playwright rendering** — opt-in browser rendering per request via `meta["playwright"] = True`, page interactions (click / scroll / wait / screenshot), and a reusable browser context pool.
- **Built-in anti-block toolkit (opt-in)** — UA / header rotation middleware, proxy pool with health checks (`http` / `https` / `socks5`), isolated session pools, and smart retry with exponential backoff.

## 📦 Requirements & Installation

- **Python 3.12+** (Linux, Windows, macOS, BSD)

```shell
# Basic install
pip install aiofox

# All optional dependencies
pip install aiofox[all]

# Specific HTTP backend
pip install aiofox[aiohttp,httpx]

# Latest version from GitHub
pip install git+https://github.com/izetaiota/Aiofox
```

### Install from Source

```shell
git clone https://github.com/izetaiota/Aiofox.git
cd Aiofox
python -m venv .venv
source .venv/bin/activate          # Windows Git Bash: source .venv/Scripts/activate
pip install -e .
```

### Optional Extras

| Extra | Installs | Use Case |
|---|---|---|
| `aiofox[httpx]` | `httpx[http2]` | HTTP/2 support for the default `HttpxDownloadHandler` |
| `aiofox[aiohttp]` | `aiohttp`, `cryptography` | `AioHttpDownloadHandler` |
| `aiofox[requests]` | `requests` | `RequestsDownloadHandler` |
| `aiofox[curl_cffi]` | `curl_cffi` | Browser TLS impersonation via `CurlCffiDownloadHandler` |
| `aiofox[rabbitmq]` | `pika` | RabbitMQ priority queue utilities |
| `aiofox[all]` | all of the above | Everything |

## 🚀 Quick Start

### Create a Project and a Spider

```shell
aiofox startproject myproject
cd myproject
aiofox genspider myspider

# or generate a standalone single-file spider
aiofox onespider single_quotes
```

### Example: HTTP Spider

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

### Run Spiders

```shell
# Run a spider inside a project
aiofox crawl quotes

# Run a standalone spider file
aiofox runspider quotes.py

# List all CLI commands
aiofox -h
```

### Run from Python Code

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

## 📌 Request Meta Reference

| Key | Type | Status | Description |
|---|---|---|---|
| `proxy` | `str \| dict` | ✅ Available | Per-request proxy (`httpx` also accepts a dict for scheme-specific `mounts`) |
| `TLS_CIPHERS` | `bool` | ✅ Available | Enable random TLS cipher suites or `curl_cffi` browser impersonation for this request |
| `allow_redirects` | `bool` | ✅ Available | Follow redirects in `RequestsDownloadHandler` (default `True`) |
| `playwright` | `bool` | 🚧 Roadmap | Route this request through Playwright browser rendering |
| `playwright_wait` | `str` | 🚧 Roadmap | CSS selector to wait for |
| `playwright_wait_type` | `str` | 🚧 Roadmap | Wait mode: `selector` / `load` / `domcontentloaded` |
| `playwright_timeout` | `int` | 🚧 Roadmap | Browser timeout (ms) |
| `playwright_screenshot` | `bool` | 🚧 Roadmap | Take a screenshot |
| `playwright_screenshot_path` | `str` | 🚧 Roadmap | Screenshot save path |
| `playwright_proxy` | `str` | 🚧 Roadmap | Per-request browser proxy |
| `playwright_cookies` | `list` | 🚧 Roadmap | Custom browser cookies |
| `playwright_page_action` | `callable` | 🚧 Roadmap | Custom page interaction callback |
| `session_id` | `str` | 🚧 Roadmap | Bind the request to an isolated browser session |

## ⚙️ Configuration & Distributed Crawling

Configure in your project `settings.py` or in `Spider.custom_settings`:

### Concurrency & Downloading

```python
# Concurrency
CONCURRENT_ITEMS = 100
CONCURRENT_REQUESTS = 16
CONCURRENT_REQUESTS_PER_DOMAIN = 8
CONCURRENT_REQUESTS_PER_IP = 0

# Delay & timeout (seconds)
DOWNLOAD_DELAY = 0
DOWNLOAD_TIMEOUT = 20
RANDOMIZE_DOWNLOAD_DELAY = True

# HTTP backend
DOWNLOAD_HANDLER = "aiofox.core.downloader.handlers.aiohttp.AioHttpDownloadHandler"
# Other options:
# DOWNLOAD_HANDLER = "aiofox.core.downloader.handlers.httpx.HttpxDownloadHandler"   # default
# DOWNLOAD_HANDLER = "aiofox.core.downloader.handlers.requests.RequestsDownloadHandler"
# DOWNLOAD_HANDLER = "aiofox.core.downloader.handlers.curl_cffi.CurlCffiDownloadHandler"
```

### Redis Distributed Crawling

```python
# Scheduler (memory by default; switch to RedisScheduler for distributed mode)
SCHEDULER = "aiofox.core.scheduler.redis.RedisScheduler"

# Redis connection
REDIS_URI = "redis://localhost:6379"
QUEUE_KEY = "%(spider)s:requests"
```

Run the same spider on multiple machines pointing at the same Redis server to consume the queue together.

### Response Parsing API

```python
# CSS selectors
title = response.css('title::text').get()
all_links = response.css('a::attr(href)').getall()

# XPath
title = response.xpath('//title/text()').get()
all_links = response.xpath('//a/@href').getall()

# Follow links
yield response.follow('next-page.html', self.parse)
yield from response.follow_all(css='a.product::attr(href)', callback=self.parse_product)
```

## 📖 Documentation

The full documentation lives in [`doc/`](./doc/):

| Document | Description |
|---|---|
| [Documentation Index (中文)](./doc/README_ZH.md) | Central documentation hub |
| [English Overview](./doc/README_EN.md) | English summary and quick links |
| [Quick Start & CLI](./doc/quickstart.md) | Installation, CLI commands, `aiofox.cfg`, Spider / Request / Response API |
| [Architecture](./doc/architecture.md) | Async data flow, dependency injection, `task_beat` / `heart_beat`, backpressure |
| [Settings Reference](./doc/settings.md) | All 52 settings with priorities and `AIOFOX_*` environment variables |
| [Core Components](./doc/components.md) | HTTP backends, schedulers, middlewares, pipelines, extensions, signals, logging |
| [Practical Examples](./doc/examples.md) | POST requests, proxies, retry middleware, JSONL pipeline, Redis producers, multi-spider runs |
| [API Reference](./doc/api-reference.md) | `Settings`, `StatsCollector`, queues, `call_grace_instance`, `aiofox.utils` |
| [FAQ & Troubleshooting](./doc/faq.md) | Redis callback rules, empty `start_urls`, `custom_settings` scope, `Settings.freeze`, performance |
| [Migration from aioscpy](./doc/migrate-from-aioscpy.md) | Rename mapping, step-by-step migration, Python 3.12 changes |
| [Testing & Contributing](./doc/testing-and-contributing.md) | Unit tests, coverage, profiling, PEP 621 packaging |
| [Changelog](./CHANGELOG.md) | Release history |

## 🧪 Testing

```shell
python -W default -m tests.run_tests
```

See [Testing & Contributing](./doc/testing-and-contributing.md) for coverage, end-to-end smoke tests, and profiling.

## ⚠️ Important Notes

1. The roadmap browser pipeline will bypass regular HTTP downloader middlewares; UA and fingerprint settings will use dedicated Playwright configuration.
2. Browser rendering is far more resource-intensive than plain HTTP; keep its concurrency low.
3. Anti-block components only improve success rates and cannot guarantee bypassing every protection layer.
4. Use this project only for lawful public-data collection and comply with the target site's `robots.txt` and applicable laws.

## 🤝 Contributing & Acknowledgements

Issues and pull requests are welcome.

Aiofox stands on the shoulders of these excellent open-source projects:

- [aioscpy](https://github.com/ihandmine/aioscpy) — upstream project
- [Scrapy](https://github.com/scrapy/scrapy)
- [aiohttp](https://github.com/aio-libs/aiohttp/)
- [httpx](https://github.com/encode/httpx)
- [loguru](https://github.com/Delgan/loguru)

## License

[MIT](./LICENSE) © 2022 ihandmine, 2026 izetaiota

<p align="center">
  <img src="./doc/images/aiofox-logo.svg" alt="AIOFOX - Hybrid HTTP & Playwright Scraping Framework" width="100%">
</p>

<p align="center">
  <strong>English</strong> • <a href="./doc/README_ZH.md">中文文档</a> • <a href="./ROADMAP.md">Roadmap</a> • <a href="./CHANGELOG.md">Changelog</a> • <a href="./LICENSE">MIT License</a>
</p>

**Aiofox** is a fast, high-level asynchronous web crawling and scraping framework built on **Python 3.12+ asyncio**. Derived from [aioscpy](https://github.com/ihandmine/aioscpy), it keeps the Scrapy-style developer experience while modernizing the engine, HTTP backends, packaging, and distributed scheduling for the current Python ecosystem.

> **Status:** hybrid HTTP + Playwright rendering, built-in retry and duplicate filtering, per-domain concurrency, `Item` validation and feed export are implemented on `main` and not released yet (see *Unreleased* in the [Changelog](./CHANGELOG.md)). Advanced anti-block features are still on the roadmap.

## ✨ Features

### Available Now

- **Scrapy-style API, fully asyncio-native** — `Spider`, `Request` / `FormRequest` / `JsonRequest`, `TextResponse` (CSS / XPath / `follow` / `follow_all` / `await response.json`), downloader middlewares, item pipelines, extensions, 15 signals, and priority-aware `Settings`.
- **Hybrid HTTP + Playwright in one spider** — flag the requests that need JavaScript with `meta["playwright"] = True`; they are rendered by a pooled browser (optional extra) with `session_id` context isolation, resource blocking, wait strategies and automatic restart after a crash, while every other request keeps going through HTTP.
- **5 pluggable HTTP backends** — `httpx` (default), `aiohttp`, `requests`, `curl_cffi`, and `pyhttpx`, switched with a single `DOWNLOAD_HANDLER` setting.
- **Built-in reliability** — per-domain concurrency and delay slots, `RetryMiddleware` with exponential backoff that honours `Retry-After`, and a memory `DupeFilter` wired into the scheduler.
- **Item model and feed export** — declarative `Item` / `Field` with validation before the pipelines, and JSON Lines / CSV export through `-o` / `-O` / `-t` or the `FEEDS` setting.
- **Distributed crawling with Redis** — `RedisScheduler` backed by `redis.asyncio` sorted-set priority queues, plus a synchronous producer queue for external task feeders.
- **Adaptive concurrency & backpressure** — optional `AdaptiveConcurrencyMiddleware` that tunes concurrency from response latency, plus downloader/scraper backpressure and heartbeat-driven garbage collection.
- **Proxy & TLS control per request** — `meta["proxy"]`, random TLS cipher suites, and browser impersonation via `curl_cffi` (`TLS_CIPHERS`).
- **Lightweight dependency injection & loguru logging** — automatic `self.di` / `self.logger` injection, console Unicode icon auto-detection, and file log rotation.

### 🚧 Roadmap Highlights (see [ROADMAP.md](./ROADMAP.md))

- **`v0.1.x` (MVP)** — implemented on `main`, unreleased: hybrid HTTP + Playwright browser pool (`meta["playwright"] = True`, resource blocking, `session_id` context isolation, crash restart), memory `DupeFilter`, per-domain concurrency slots, exponential-backoff `RetryMiddleware`, `Item` validation + JSONL/CSV export (`-o`), and `aiofox new` / `aiofox run` CLI shortcuts.
- **`v0.2.x` (Stable Beta)** — `RedisDupeFilter` & crawl resume, Playwright interaction wrappers (`wait` / `screenshot` / `page_action`) & per-context proxy binding, opt-in local cache hook, `aiofox shell`, full type annotations, and MongoDB/MySQL sample pipelines.
- **`v0.3.x ~ v1.0.0` (Ecosystem)** — Proxy pool with health checks (`http` / `https` / `socks5`), anti-crawl detection markers, Prometheus metrics, optional Web UI plugin, distributed sharding, and Docker deployment.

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
| `aiofox[playwright]` | `playwright` | Browser rendering for requests with `meta["playwright"] = True`; run `playwright install chromium` afterwards |
| `aiofox[all]` | all optional HTTP & queue extras | Everything except the Playwright extra and browser binaries |

## 🚀 Quick Start

### Create a Project and a Spider

```shell
aiofox startproject myproject      # aiofox new myproject does the same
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

### Example: Hybrid Spider (HTTP + Browser)

The listing under `/js/` is built by a page script, so its requests are flagged for the browser; nothing else changes.

```python
from aiofox.http import Request
from aiofox.item import Field, Item
from aiofox.spider import Spider


class QuoteItem(Item):
    text = Field(py_type=str, required=True)
    author = Field(py_type=str)


class JsQuotesSpider(Spider):
    name = 'js_quotes'
    start_urls = ['https://quotes.toscrape.com/js/']

    async def start_requests(self):
        yield Request(self.start_urls[0], meta={'playwright': True})

    async def parse(self, response):
        # the DOM after the browser ran the page script
        for quote in response.css('div.quote'):
            yield QuoteItem(text=quote.css('span.text::text').get(),
                            author=quote.css('small.author::text').get())
        next_page = response.css('li.next a::attr(href)').get()
        if next_page is not None:
            yield response.follow(next_page, meta={'playwright': True})
```

A larger runnable example that mixes static pages, author pages and JS pages in one crawl lives in [`example/hybrid_quotes.py`](./example/hybrid_quotes.py).

### Run Spiders

```shell
# Run a spider inside a project, exporting the items as JSON Lines
aiofox crawl quotes -o quotes.jsonl

# Run a standalone spider file (aiofox run quotes.py does the same)
aiofox runspider quotes.py

# Inside a project that defines exactly one spider
aiofox run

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
| `proxy` | `str \| dict` | ✅ `v0.1.x` | Per-request proxy (`httpx` also accepts a dict for scheme-specific `mounts`) |
| `TLS_CIPHERS` | `bool` | ✅ `v0.1.x` | Enable random TLS cipher suites or `curl_cffi` browser impersonation for this request |
| `allow_redirects` | `bool` | ✅ `v0.1.x` | Follow redirects in `RequestsDownloadHandler` (default `True`) |
| `playwright` | `bool` | ✅ `v0.1.x` | Route this request through the Playwright browser pool (HTTP is the default) |
| `playwright_block_resources` | `bool \| list` | ✅ `v0.1.x` | Resource types to block in browser mode (default `image` / `media` / `font`; `False` blocks nothing) |
| `session_id` | `str` | ✅ `v0.1.x` | Bind the request to a dedicated browser context (cookies & storage) kept for the whole crawl |
| `playwright_wait_until` | `str` | ✅ `v0.1.x` | Navigation stop condition for this request: `load` / `domcontentloaded` / `networkidle` / `commit` |
| `playwright_wait_for` | `str` | ✅ `v0.1.x` | CSS selector that must appear before the rendered HTML is captured |
| `download_slot` | `str` | ✅ `v0.1.x` | Share one concurrency / delay slot between requests (default: one slot per hostname) |
| `dont_retry` | `bool` | ✅ `v0.1.x` | Skip the built-in retry middleware for this request |
| `playwright_timeout` | `int` | 🚧 `v0.2.x` | Per-request browser page timeout (ms) |
| `playwright_screenshot` | `bool` | 🚧 `v0.2.x` | Capture a page screenshot |
| `playwright_screenshot_path` | `str` | 🚧 `v0.2.x` | Screenshot output path |
| `playwright_proxy` | `str` | 🚧 `v0.2.x` | Bind a proxy to the browser context |
| `playwright_cookies` | `list` | 🚧 `v0.2.x` | Custom browser cookies |
| `playwright_page_action` | `callable` | 🚧 `v0.2.x` | Custom page interaction callback (click, scroll, form fill) |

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

### Retries, Duplicate Filtering & Browser Rendering

```python
# Built-in retry: timeouts, connection errors and these status codes, with exponential backoff
RETRY_ENABLED = True
RETRY_TIMES = 2
RETRY_HTTP_CODES = [408, 429, 500, 502, 503, 504, 522, 524]

# Duplicate requests are dropped before they are scheduled (None disables it;
# keep a request out of it with Request(url, dont_filter=True))
DUPEFILTER_CLASS = "aiofox.dupefilters.MemoryDupeFilter"

# Browser requests (meta["playwright"] = True); the browser starts lazily on the first one
PLAYWRIGHT_MAX_PAGES = 4                          # pages rendered at once, across all domains
PLAYWRIGHT_BLOCK_RESOURCES = ["image", "media", "font"]
PLAYWRIGHT_WAIT_UNTIL = "load"                    # or networkidle for pages that fill in later
```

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
| [Settings Reference](./doc/settings.md) | All 76 settings with priorities and `AIOFOX_*` environment variables |
| [Core Components](./doc/components.md) | HTTP backends, schedulers, dupefilter, middlewares, `Item` model, pipelines, extensions, signals, logging |
| [Playwright Browser Rendering](./doc/playwright.md) | Per-request HTTP / browser routing, waits, `session_id` isolation, resource blocking, crash recovery |
| [Practical Examples](./doc/examples.md) | POST requests, proxies, built-in retry, Item model and JSONL/CSV export, custom pipelines, JS pages, Redis producers, multi-spider runs |
| [API Reference](./doc/api-reference.md) | `Settings`, `StatsCollector`, queues, `call_grace_instance`, `aiofox.utils` |
| [FAQ & Troubleshooting](./doc/faq.md) | Redis callback rules, empty `start_urls`, `custom_settings` scope, `Settings.freeze`, performance |
| [Migration from aioscpy](./doc/migrate-from-aioscpy.md) | Rename mapping, step-by-step migration, Python 3.12 changes |
| [Testing & Contributing](./doc/testing-and-contributing.md) | Unit tests, coverage, profiling, PEP 621 packaging |
| [Roadmap](./ROADMAP.md) | Versioned roadmap (`v0.1.x` MVP → `v1.0.0`) & design tradeoffs |
| [Gap Analysis & Backlog (中文)](./doc/gap-analysis.md) | Competitor gap analysis (Scrapy / Crawlee / scrapy-playwright / aioscpy), code-verified status, P1–P6 priorities, known defects |
| [Changelog](./CHANGELOG.md) | Release history |

## 🧪 Testing

```shell
python -W default -m tests.run_tests
```

The suite runs 155 tests in about 80 seconds. Two of them drive a real browser and are skipped unless the optional extra and a browser binary are installed (`pip install "aiofox[playwright]" && python -m playwright install chromium`).

See [Testing & Contributing](./doc/testing-and-contributing.md) for coverage, end-to-end smoke tests, and profiling.

## ⚠️ Important Notes

1. Browser requests go through the same downloader middlewares as HTTP requests (retry, stats, adaptive concurrency), but the headers, cookies and proxy set on a `Request` are not forwarded to the browser.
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

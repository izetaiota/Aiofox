![Aiofox](./images/aiofox-logo.svg)

# Aiofox

A fast, high-level asynchronous web crawling and scraping framework built on Python 3.12+ `asyncio`.

English | [中文文档中心](./README_ZH.md) | [Project README](../README.md) | [Roadmap](../ROADMAP.md) | [Changelog](../CHANGELOG.md)

---

## Overview

Aiofox is derived from [ihandmine/aioscpy](https://github.com/ihandmine/aioscpy) and modernized for **Python 3.12+** and current async HTTP/Redis libraries. It combines a familiar Scrapy-style API with an asyncio-native execution engine.

### Core Capabilities (Available Now)

- **Python 3.12+ Asyncio Engine**: Powered by `asyncio` + `anyio`, with batched scheduling (`task_beat`), periodic garbage collection (`heart_beat`), and downloader/scraper backpressure protection.
- **Scrapy-like Developer Experience**: `Spider`, `Request` / `FormRequest` / `JsonRequest`, `TextResponse` (CSS / XPath / `follow` / `follow_all` / `await response.json`), Downloader Middlewares, Item Pipelines, Extensions, and 14 Signals.
- **Multiple HTTP Backends**: Built-in `httpx` (default, compatible with `httpx >= 0.28`), `aiohttp` (`>= 3.10`), `requests`, `curl_cffi`, and `pyhttpx` handlers with per-request proxy (`http` / `socks5` / `socks5h`) and TLS cipher/impersonation options (a request that imitates a browser goes with that browser's own `User-Agent`); the first four keep their connections open between requests.
- **Distributed Crawling**: Built-in `RedisScheduler` backed by `redis.asyncio` ZSET priority queues with per-worker heartbeats, request acknowledgements and in-flight recovery, `RedisDupeFilter` sharing fingerprints across workers, plus standalone synchronous Redis and RabbitMQ queue utilities.
- **Sharding & Node Status**: `ShardedRedisScheduler` splits a crawl in shards — one Redis queue per shard, one node each — and every node sends the requests it finds to the queue of their shard, found from the request alone (by host, or by fingerprint); with `NODE_STATUS_ENABLED` each node reports to Redis what it has done and `aiofox nodes` shows them all ([guide, in Chinese](./distributed.md)).
- **Adaptive Concurrency & AutoThrottle**: Built-in `AdaptiveConcurrencyMiddleware` adjusting concurrency dynamically based on response latency, and the opt-in `AutoThrottleMiddleware` pacing every domain by the latency of its responses (`AUTOTHROTTLE_ENABLED`).
- **Proxy Pool & Ban Detection**: Opt-in `ProxyPoolMiddleware` (proxies from a list, a file or an API, swapped at once when a connection fails, paused when they keep failing, health-checked) and `BanDetectionMiddleware` (marks the responses that show the site refused the request and fetches them again later, through another proxy or in the browser).
- **Hybrid HTTP + Playwright Rendering**: Requests flagged with `meta["playwright"] = True` are rendered by a pooled browser (optional extra) with `session_id` context isolation, resource blocking, wait strategies and automatic browser restart; every other request keeps going through the HTTP downloader. Declarative page actions (click / fill / press / scroll / wait), screenshots, per-request `playwright_cookies` / `playwright_proxy` and context fingerprint settings (`PLAYWRIGHT_USER_AGENT`, `PLAYWRIGHT_VIEWPORT`, `PLAYWRIGHT_LOCALE`, `PLAYWRIGHT_TIMEZONE_ID`) are supported.
- **Built-in Reliability**: Per-domain concurrency slots, `RetryMiddleware` (exponential backoff, honours `Retry-After`) and `MemoryDupeFilter` request deduplication.
- **Crawl Resume & Graceful Shutdown**: `Ctrl+C` / `SIGTERM` close the open spiders normally (in-flight requests go back to the scheduler, `finish_reason` is `shutdown`); with `JOBDIR` set, the queue, the in-flight requests and the seen fingerprints survive an interruption.
- **Opt-in Downloader Middlewares & HTTP Cache**: auto-routing of pages that need JavaScript to the browser, `DEFAULT_HEADERS` / `USER_AGENT` (a list value is picked per domain and kept), redirects, cookies with named jars, HTTP error filtering and an HTTP cache — on disk by default, in Redis with `HTTPCACHE_STORAGE` — all off until their setting turns them on.
- **Item Model & Feed Export**: Declarative `Item` / `Field` with validation, and JSON Lines / CSV export through `-o` / `-O` / `-t` or the `FEEDS` setting.
- **Media Pipelines & `engine.download()`**: `FilesPipeline` / `ImagesPipeline` store the files and images an item lists by content hash (SHA-1), with thumbnails and size filters for images (Pillow); `await crawler.engine.download(request, spider)` bypasses the scheduler but keeps every downloader middleware.
- **Database Pipelines**: `MongoPipeline` / `MySQLPipeline` (optional extras `aiofox[mongodb]` / `aiofox[mysql]`) store items in batches, keep a batch the database does not take for the next try, and store one record per value of a unique key.
- **Plugins**: middlewares, item pipelines, extensions and settings can ship as packages of their own; a project turns one on by naming it in `PLUGINS`, and whatever a plugin stores has the `addon` priority, below everything the project, the spider and the command line give. `aiofox newplugin <name>` creates a plugin package from a template, `aiofox plugins` lists the plugins installed and what each of them adds ([guide, in Chinese](./plugins.md)).
- **Debugging CLI & Type Annotations**: `aiofox shell` interactive console (`fetch` / `view` / `--snapshot`) and `aiofox list`; the whole package is type-annotated and ships `py.typed`, checked with mypy (`pip install "aiofox[dev]"` then `python -m mypy`).
- **Lightweight Dependency Injection**: Automatic `self.di` and `loguru` logger injection with console Unicode icon auto-detection (`LOG_ICON` / `LOG_FILE_ICON`).
- **Runtime Metrics**: `MetricsMiddleware` counts attempts, responses, failures and latency per spider and domain on `crawler.metrics`; `PROMETHEUS_ENABLED` serves them at `/metrics`.
- **Web UI (`aiofox web`)**: start, watch and stop a project's spiders from the browser — each crawl runs as its own process, with its log, latest items, counts and a progress chart updating live; crawls started elsewhere (a terminal, cron, Docker) show up next to them once the project sets `WEB_REPORT_DIR`. It ships inside the package and needs no extra dependency ([guide, in Chinese](./webui.md)).
- **CI & Docker**: GitHub Actions (ruff, mypy, the test suite on Python 3.12 / 3.13, the package build checked for the built pages, the front end rebuilt and compared with what is committed) and a `Dockerfile` with an HTTP-only and a browser target.

---

## Requirements & Installation

- **Python 3.12+**
- Linux, Windows, macOS, BSD

```shell
git clone https://github.com/izetaiota/Aiofox.git
cd Aiofox
python -m venv .venv
source .venv/bin/activate          # Windows Git Bash: source .venv/Scripts/activate
pip install -e .
```

Optional extras:

```shell
pip install "aiofox[httpx]"        # HTTP/2 support for httpx
pip install "aiofox[curl_cffi]"    # Browser TLS impersonation via curl_cffi
pip install "aiofox[pyhttpx]"      # The pyhttpx handler
pip install "aiofox[socks]"        # socks5:// proxies with the httpx, requests and aiohttp handlers
pip install "aiofox[rabbitmq]"     # RabbitMQ queue support (pika)
pip install "aiofox[playwright]"   # JS page rendering; afterwards run: playwright install chromium
pip install "aiofox[images]"       # Image pipelines: thumbnails and size filters (Pillow)
pip install "aiofox[mongodb]"      # MongoPipeline (pymongo)
pip install "aiofox[mysql]"        # MySQLPipeline (PyMySQL)
pip install "aiofox[dev]"          # Linting, type checking and test dependencies (ruff, mypy, fakeredis, Pillow)
pip install "aiofox[all]"          # All optional HTTP & queue dependencies
```

---

## Quick Start

### Project Mode

```shell
aiofox startproject myproject
cd myproject
aiofox genspider myspider
aiofox crawl myspider

# Or the same from the browser: the Web UI on http://127.0.0.1:8090 (sign in as aiofox / aiofox)
aiofox web
```

### Standalone Spider Script

```python
from aiofox.spider import Spider


class QuotesSpider(Spider):
    name = "quotes"
    custom_settings = {"SPIDER_IDLE": False}
    start_urls = ["https://quotes.toscrape.com/tag/humor/"]

    async def parse(self, response):
        for quote in response.css("div.quote"):
            yield {
                "author": quote.xpath("span/small/text()").get(),
                "text": quote.css("span.text::text").get(),
            }
        next_page = response.css('li.next a::attr("href")').get()
        if next_page is not None:
            yield response.follow(next_page, self.parse)


if __name__ == "__main__":
    QuotesSpider().start()
```

Run it and export the items; `aiofox run` also works inside a project with a single spider:

```shell
aiofox runspider quotes.py -o quotes.jsonl -L INFO
```

Inspect a page in an interactive console bound to the response (and list the spiders a project defines):

```shell
aiofox shell https://quotes.toscrape.com/page/2/
aiofox list
```

### Mixing HTTP and Browser Requests

Add `meta["playwright"] = True` to the requests that need JavaScript; the rest of the spider is unchanged:

```python
from aiofox.http import Request

    async def start_requests(self):
        # the listing is rendered by a script, so it goes through the browser
        yield Request(self.start_urls[0], meta={"playwright": True})
```

See [Playwright Browser Rendering (中文)](./playwright.md) and the runnable examples `example/hybrid_quotes.py` and `example/auto_routing_quotes.py` (the latter sends pages to the browser only when the response shows they needed it). `example/login_quotes.py` logs in through a CSRF-protected form, `example/ajax_quotes.py` reads the JSON API behind a site, `example/proxy_pool_quotes.py` goes through a proxy pool, `example/redis_workers/` is a crawl shared by several processes through a Redis queue, and `example/redis_shards/` the same crawl split in shards, one node per shard.

Run tests and the type checker:

```shell
python -W default -m tests.run_tests
python -m mypy    # needs pip install "aiofox[dev]"; config in pyproject.toml [tool.mypy]
```

---

## Full Documentation (Chinese)

- [Documentation Index](./README_ZH.md)
- [Quick Start, CLI & Development Guide](./quickstart.md)
- [Architecture & Internals](./architecture.md)
- [Settings Reference](./settings.md)
- [Core Components (Handlers, Schedulers, Middlewares, Pipelines, Signals, Logging)](./components.md)
- [Crawl Resume & Redis（断点续爬与 Redis）](./persistence.md)
- [Distributed Sharding & Node Status（分布式分片与节点状态）](./distributed.md)
- [Downloader Middlewares & Cache（内置中间件与缓存）](./middlewares.md)
- [Files & Images Pipelines（文件与图片管道）](./pipelines.md)
- [Database Pipelines: MongoDB / MySQL（数据库管道）](./databases.md)
- [Plugins: `PLUGINS`, `aiofox newplugin`, `aiofox plugins`（插件）](./plugins.md)
- [Debugging Tools（调试工具）](./debugging.md)
- [Playwright Browser Rendering](./playwright.md)
- [Runtime Metrics & Prometheus（运行指标与 Prometheus）](./metrics.md)
- [Web UI（中文）](./webui.md)
- [Proxy Pool & Ban Detection（代理池与反爬检测）](./anti-block.md)
- [Local Capture + Images Pipeline（本地抓包配合图片管道）](./capture-pipeline.md)
- [Practical Examples](./examples.md)
- [API & Utilities Reference](./api-reference.md)
- [FAQ & Troubleshooting](./faq.md)
- [Migration from aioscpy & Python 3.12 Upgrade](./migrate-from-aioscpy.md)
- [Testing & Contributing](./testing-and-contributing.md)
- [Contributing (English)](../CONTRIBUTING.md)
- [Gap Analysis & Engineering Backlog（差距分析与优化路线）](./gap-analysis.md)

---

## License & Acknowledgements

Licensed under the [MIT License](../LICENSE). Originally forked from [ihandmine/aioscpy](https://github.com/ihandmine/aioscpy) and inspired by [Scrapy](https://github.com/scrapy/scrapy), [httpx](https://github.com/encode/httpx), [aiohttp](https://github.com/aio-libs/aiohttp/), and [loguru](https://github.com/Delgan/loguru). The Web UI is built on the open-source template [Art Design Pro](https://github.com/Daymychen/art-design-pro) (MIT); the licences of the template and of every open-source package in the pages ship next to them.

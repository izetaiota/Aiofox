<p align="center">
  <img src="https://raw.githubusercontent.com/izetaiota/Aiofox/main/doc/images/aiofox-logo.svg" alt="AIOFOX - Hybrid HTTP & Playwright Scraping Framework" width="100%">
</p>

<p align="center">
  <strong>English</strong> • <a href="https://github.com/izetaiota/Aiofox/blob/main/doc/README_ZH.md">中文文档</a> • <a href="https://github.com/izetaiota/Aiofox/blob/main/ROADMAP.md">Roadmap</a> • <a href="https://github.com/izetaiota/Aiofox/blob/main/CHANGELOG.md">Changelog</a> • <a href="https://github.com/izetaiota/Aiofox/blob/main/LICENSE">MIT License</a>
</p>

<p align="center">
  <a href="https://github.com/izetaiota/Aiofox/actions/workflows/ci.yml"><img src="https://github.com/izetaiota/Aiofox/actions/workflows/ci.yml/badge.svg" alt="CI"></a>
  <a href="https://pypi.org/project/aiofox/"><img src="https://img.shields.io/pypi/v/aiofox" alt="PyPI"></a>
  <a href="https://pypi.org/project/aiofox/"><img src="https://img.shields.io/pypi/pyversions/aiofox" alt="Python versions"></a>
</p>

**Aiofox** is a fast, high-level asynchronous web crawling and scraping framework built on **Python 3.12+ asyncio**. Derived from [aioscpy](https://github.com/ihandmine/aioscpy), it keeps the Scrapy-style developer experience while modernizing the engine, HTTP backends, packaging, and distributed scheduling for the current Python ecosystem.

> **Status:** hybrid HTTP + Playwright rendering, crawl resume (graceful shutdown, `JOBDIR`, Redis queue with acknowledgements), opt-in downloader middlewares and an HTTP cache, `FilesPipeline` / `ImagesPipeline`, `aiofox shell`, full type annotations, built-in retry and duplicate filtering, per-domain concurrency, `Item` validation and feed export, connection reuse, runtime metrics with a Prometheus endpoint, a proxy pool with health checks, ban detection, CI and a Dockerfile, the Web UI (`aiofox web`), distributed sharding with node status (`ShardedRedisScheduler`, `aiofox nodes`), pluggable cache backends, the latency-based `AutoThrottleMiddleware`, plugin templates, the MongoDB / MySQL pipelines and a request that imitates a browser going with that browser's own `User-Agent` are released as **v1.0.0** (see the [Changelog](https://github.com/izetaiota/Aiofox/blob/main/CHANGELOG.md)).

## ✨ Features

### Available Now

- **Scrapy-style API, fully asyncio-native** — `Spider`, `Request` / `FormRequest` / `JsonRequest`, `TextResponse` (CSS / XPath / `follow` / `follow_all` / `await response.json`), downloader middlewares, item pipelines, extensions, 14 signals, and priority-aware `Settings`.
- **Hybrid HTTP + Playwright in one spider** — flag the requests that need JavaScript with `meta["playwright"] = True`; they are rendered by a pooled browser (optional extra) with `session_id` context isolation, resource blocking, wait strategies and automatic restart after a crash, while every other request keeps going through HTTP.
- **5 pluggable HTTP backends** — `httpx` (default), `aiohttp`, `requests`, `curl_cffi`, and `pyhttpx`, switched with a single `DOWNLOAD_HANDLER` setting; the first four keep their connections open between requests (`DOWNLOAD_KEEP_ALIVE`), verify TLS certificates (`DOWNLOAD_TLS_VERIFY`) and take `socks5` / `socks5h` proxies as well as `http` ones.
- **Built-in reliability** — per-domain concurrency and delay slots, `RetryMiddleware` with exponential backoff that honours `Retry-After`, and a memory `DupeFilter` wired into the scheduler.
- **Proxy pool & ban detection (opt-in)** — `PROXY_POOL_ENABLED` hands every request a proxy from a list, a file or an API and swaps it at once when the connection fails; failing proxies are paused, health-checked and dropped. `BAN_DETECTION_ENABLED` marks the responses that show the site refused the request (status codes, body patterns, CSS selectors, a spider hook) and fetches them again later, through another proxy or in the browser, up to `BAN_MAX_DIVERT` times.
- **Runtime metrics & Prometheus** — `MetricsMiddleware` counts attempts, responses, failures and latency per spider and domain, follows where the items go and what the downloader is doing, all readable on `crawler.metrics`; `PROMETHEUS_ENABLED` serves them at `/metrics` in the Prometheus text format, without a new runtime dependency.
- **Web UI (`aiofox web`)** — start, watch and stop the spiders of a project from the browser: each crawl runs as its own `aiofox run` process, with its log, its latest items, its counts and a progress chart updating live; crawls started elsewhere (a terminal, cron, Docker) show up next to them once the project sets `WEB_REPORT_DIR`. It ships inside the package, needs no extra dependency and contacts no third-party host ([guide](https://github.com/izetaiota/Aiofox/blob/main/doc/webui.md), in Chinese).
- **Crawl resume & graceful shutdown** — `Ctrl+C` / `SIGTERM` close the open spiders the normal way (in-flight requests go back to the scheduler, `finish_reason` is `shutdown`); set `JOBDIR` and the queue, the in-flight requests and the seen fingerprints survive an interruption; the Redis queue acknowledges requests and hands a dead worker's in-flight requests back to the queue.
- **Opt-in downloader middlewares & HTTP cache** — all registered in `DOWNLOADER_MIDDLEWARES_BASE`, each off until its setting turns it on: auto-routing of pages that turn out to need JavaScript to the browser, `DEFAULT_HEADERS` / `USER_AGENT` (a list value is picked per domain and kept), redirects with cross-host credential stripping, cookies with named jars, non-2xx filtering, and an HTTP cache (on disk, or in Redis with `HTTPCACHE_STORAGE`); verbose logging and response snapshots for debugging.
- **Item model and feed export** — declarative `Item` / `Field` with validation before the pipelines, and JSON Lines / CSV export through `-o` / `-O` / `-t` or the `FEEDS` setting.
- **Media pipelines & `engine.download()`** — `FilesPipeline` / `ImagesPipeline` download the URLs an item lists and store them by content hash (SHA-1, no duplicates), with thumbnails and size filters for images (Pillow); `await crawler.engine.download(request, spider)` bypasses the scheduler but keeps every downloader middleware.
- **Database pipelines** — `MongoPipeline` / `MySQLPipeline` (optional extras `aiofox[mongodb]` / `aiofox[mysql]`) store items in batches: a batch the database does not take is kept for the next try, only what the database refuses for good is given up, and a unique key stores one record per value.
- **Plugins** — package middlewares, item pipelines, extensions and settings of your own as a pip-installable plugin and name it in `PLUGINS`; installing the package alone changes nothing, and whatever a plugin stores has the `addon` priority, so the project's own settings always win. `aiofox newplugin <name>` creates a plugin package from a template and `aiofox plugins` lists the plugins installed and what each of them adds.
- **Playwright page actions & screenshots** — declarative `playwright_page_action` steps (click / fill / press / scroll / wait) or a callable receiving the page, screenshots into the response meta or to disk, per-request `playwright_cookies` / `playwright_proxy`, and context fingerprint settings (`PLAYWRIGHT_USER_AGENT`, `PLAYWRIGHT_VIEWPORT`, `PLAYWRIGHT_LOCALE`, `PLAYWRIGHT_TIMEZONE_ID`).
- **Distributed crawling with Redis** — `RedisScheduler` backed by `redis.asyncio` sorted-set priority queues with per-worker heartbeats and in-flight recovery, `RedisDupeFilter` sharing fingerprints across workers, plus a synchronous producer queue for external task feeders. To split a crawl between nodes, `ShardedRedisScheduler` keeps one queue per shard and routes every request by a stable hash of its host (or of its fingerprint), and `NODE_STATUS_ENABLED` with `aiofox nodes` show what each node has done.
- **Debugging CLI & typed package** — `aiofox shell` interactive console (`fetch` / `view` / `--snapshot`, runs with the project's settings and middlewares) and `aiofox list`; the whole package is type-annotated and ships `py.typed`, checked with mypy (`pip install "aiofox[dev]"` then `python -m mypy`).
- **Adaptive concurrency & backpressure** — optional `AdaptiveConcurrencyMiddleware` that tunes concurrency from response latency, the opt-in `AutoThrottleMiddleware` that paces every domain by the latency of its responses (`AUTOTHROTTLE_ENABLED`), plus downloader/scraper backpressure and heartbeat-driven garbage collection.
- **Proxy & TLS control per request** — `meta["proxy"]` (HTTP and SOCKS, see the `socks` extra), random TLS cipher suites, the browser `curl_cffi` imitates (`CURL_IMPERSONATE` or `meta["impersonate"]`) together with that browser's own `User-Agent` and client hints, and `PLAYWRIGHT_INIT_SCRIPTS` run in every browser context before the pages' own scripts.
- **Lightweight dependency injection & loguru logging** — automatic `self.di` / `self.logger` injection, console Unicode icon auto-detection, and file log rotation.

### 🚧 Roadmap Highlights (see [ROADMAP.md](https://github.com/izetaiota/Aiofox/blob/main/ROADMAP.md))

- **`v0.1.x` (MVP)** — shipped in `v0.2.0`: hybrid HTTP + Playwright browser pool (`meta["playwright"] = True`, resource blocking, `session_id` context isolation, crash restart), memory `DupeFilter`, per-domain concurrency slots, exponential-backoff `RetryMiddleware`, `Item` validation + JSONL/CSV export (`-o`), and `aiofox new` / `aiofox run` CLI shortcuts.
- **`v0.2.x` (Stable Beta)** — shipped in `v0.2.0`: crawl resume (graceful shutdown, `JOBDIR`, crash-safe Redis queue, `RedisDupeFilter`), opt-in downloader middlewares (auto browser routing, headers / UA, redirects, cookies, HTTP error filtering, HTTP cache), Playwright page actions / screenshots / per-request cookies & proxies / context fingerprint settings, `engine.download()`, `FilesPipeline` / `ImagesPipeline`, `aiofox shell` / `aiofox list`, full type annotations with `py.typed` + mypy. The MongoDB / MySQL pipelines came after it and ship in `v1.0.0`.
- **`v0.3.x` (Ecosystem & Advanced)** — shipped in `v0.3.0`: connection reuse in the HTTP handlers, runtime metrics with the Prometheus endpoint, the proxy pool with health checks, ban detection markers and diversions, fingerprint settings, new examples (login, JSON API, proxy pool, Redis workers), GitHub Actions CI and a Dockerfile.
- **Web UI** — shipped in `v1.0.0`: `aiofox web` starts, watches and stops a project's crawls from the browser, and shows crawls started elsewhere next to them (`WEB_REPORT_DIR`); built on the open-source template [Art Design Pro](https://artd.pro) and shipped inside the package.
- **`v1.0.0` (Production & Ecosystem)** — shipped in `v1.0.0`: distributed sharding (`ShardedRedisScheduler`: one Redis queue per shard, every node routes what it finds by a stable hash) with node status (`NODE_STATUS_ENABLED`, `aiofox nodes`), pluggable cache backends (`CacheStorage`, a Redis storage), the latency-based `AutoThrottleMiddleware`, plugin templates (`PLUGINS`, `aiofox newplugin`, `aiofox plugins`), the MongoDB / MySQL pipelines, and a request that imitates a browser going with that browser's own `User-Agent` (`CURL_IMPERSONATE_USER_AGENT`).

## 📦 Requirements & Installation

- **Python 3.12+** (Linux, Windows, macOS, BSD)

```shell
# Basic install
pip install aiofox

# All optional dependencies
pip install aiofox[all]

# Specific HTTP backend
pip install aiofox[aiohttp,httpx]

# Browser rendering, image pipelines, database pipelines, development & testing tools
pip install "aiofox[playwright]"
pip install "aiofox[images]"
pip install "aiofox[mongodb]"        # MongoPipeline
pip install "aiofox[mysql]"          # MySQLPipeline
pip install "aiofox[dev]"

# SOCKS proxies with the httpx, requests and aiohttp backends
pip install "aiofox[socks]"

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
| `aiofox[pyhttpx]` | `pyhttpx` | `PyHttpxDownloadHandler` |
| `aiofox[socks]` | `httpx[socks]`, `requests[socks]`, `aiohttp-socks` | `socks5://` and `socks5h://` proxies with the httpx, requests and aiohttp backends (`curl_cffi` needs nothing more) |
| `aiofox[rabbitmq]` | `pika` | RabbitMQ priority queue utilities |
| `aiofox[playwright]` | `playwright` | Browser rendering for requests with `meta["playwright"] = True`; run `playwright install chromium` afterwards |
| `aiofox[images]` | `Pillow` | `ImagesPipeline` thumbnails and size filters |
| `aiofox[mongodb]` | `pymongo` | `MongoPipeline` |
| `aiofox[mysql]` | `PyMySQL` | `MySQLPipeline` |
| `aiofox[dev]` | `ruff`, `mypy`, `fakeredis[lua]`, `Pillow`, `prometheus_client`, the SOCKS libraries | Linting, type checking and the test suite (the Redis tests run on fakeredis) |
| `aiofox[all]` | all optional HTTP & queue extras | Everything except the `playwright`, `images`, `mongodb`, `mysql`, `pyhttpx`, `socks` and `dev` extras |

### Run from Docker

```shell
# The HTTP backends, and Playwright with Chromium
docker build -t aiofox .
# The HTTP backends only: a much smaller image
docker build --target http -t aiofox:http .

# Run the spiders of a project on the host
docker run --rm -v "$PWD:/project" -w /project aiofox:http crawl myspider
```

`deploy/docker-compose.yml` starts Redis and a worker on a shared queue (the `example/redis_workers` crawl); add `--scale worker=3` to start more of them. `deploy/docker-compose.shards.yml` runs the sharded example (`example/redis_shards`): a Redis and three nodes, one per shard.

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

A larger runnable example that mixes static pages, author pages and JS pages in one crawl lives in [`example/hybrid_quotes.py`](https://github.com/izetaiota/Aiofox/blob/main/example/hybrid_quotes.py). [`example/auto_routing_quotes.py`](https://github.com/izetaiota/Aiofox/blob/main/example/auto_routing_quotes.py) shows the opt-in auto-routing instead: every page is first requested over HTTP, and only the pages whose quotes are missing from the response are re-requested in the browser.

More runnable examples, all against the same site:

| Example | What it shows |
|---|---|
| [`example/single_quotes.py`](https://github.com/izetaiota/Aiofox/blob/main/example/single_quotes.py) | The smallest spider: a listing, pagination, items |
| [`example/login_quotes.py`](https://github.com/izetaiota/Aiofox/blob/main/example/login_quotes.py) | Logging in through a form that carries a CSRF token, then crawling as that user (`COOKIES_ENABLED`) |
| [`example/ajax_quotes.py`](https://github.com/izetaiota/Aiofox/blob/main/example/ajax_quotes.py) | Reading the JSON API behind a site instead of its HTML (`await response.json`) |
| [`example/proxy_pool_quotes.py`](https://github.com/izetaiota/Aiofox/blob/main/example/proxy_pool_quotes.py) | Every request through a proxy of the pool; a refused page is asked for again through another one |
| [`example/redis_workers/`](https://github.com/izetaiota/Aiofox/tree/main/example/redis_workers) | A crawl shared by several worker processes through a Redis queue, fed from outside (`feeder.py`) |
| [`example/redis_shards/`](https://github.com/izetaiota/Aiofox/tree/main/example/redis_shards) | The same crawl split in shards: one Redis queue and one node per shard, every request routed by a stable hash; `aiofox nodes` shows what each node has done |

Against another site, [`example/boss_zhipin.py`](https://github.com/izetaiota/Aiofox/blob/main/example/boss_zhipin.py) crawls the job listings of BOSS Zhipin, whose search API sits behind a JavaScript challenge: one browser session for the whole crawl, a page action that captures the API's JSON while the page scrolls, CSS selectors as the fallback, and ban detection for the pages that ask for verification.

### Run Spiders

```shell
# Run a spider inside a project, exporting the items as JSON Lines
aiofox crawl quotes -o quotes.jsonl

# Run a standalone spider file (aiofox run quotes.py does the same)
aiofox runspider quotes.py

# Inside a project that defines exactly one spider
aiofox run

# Inspect a page in an interactive console (fetch / view / --snapshot)
aiofox shell https://quotes.toscrape.com/page/2/

# List the spiders a project defines
aiofox list

# Open the Web UI of the project (http://127.0.0.1:8090): start, watch and stop crawls in the browser
# (sign in as aiofox / aiofox, the defaults)
aiofox web

# Plugins: create one from a template, and list those installed with what they add
aiofox newplugin demo
aiofox plugins

# The nodes of a crawl in shards, as they report themselves to Redis (NODE_STATUS_ENABLED)
aiofox nodes my_spider -s REDIS_URI=redis://127.0.0.1:6379/0 --watch

# List all CLI commands
aiofox -h
```

With `WEB_REPORT_DIR = '.aiofox/jobs'` in the project's `settings.py`, crawls started from a terminal, cron or Docker report into the same directory and show up in the Web UI as well.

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
| `proxy` | `str \| dict` | ✅ `v0.1.x` | Per-request proxy (`httpx` also accepts a dict for scheme-specific `mounts`); a proxy of the pool is marked by `proxy_pool` |
| `impersonate` | `str \| False` | ✅ `v0.3.x` | The browser `CurlCffiDownloadHandler` imitates for this request (`"chrome124"`); `False` imitates none. The request then goes with that browser's own `User-Agent` and client hints |
| `impersonate_user_agent` | `bool` | ✅ `v1.0.0` | Whether this request goes with the `User-Agent` of the browser it imitates; `False` sends its own. Overrides `CURL_IMPERSONATE_USER_AGENT` |
| `dont_use_proxy` | `bool` | ✅ `v0.3.x` | Keep this request away from the proxy pool |
| `dont_detect_ban` | `bool` | ✅ `v0.3.x` | Skip ban detection for this request's response |
| `TLS_CIPHERS` | `bool` | ✅ `v0.1.x` | Enable random TLS cipher suites or `curl_cffi` browser impersonation for this request |
| `allow_redirects` | `bool` | ✅ `v0.1.x` | Follow redirects in `RequestsDownloadHandler` (default `True`) |
| `playwright` | `bool` | ✅ `v0.1.x` | Route this request through the Playwright browser pool (HTTP is the default) |
| `playwright_block_resources` | `bool \| list` | ✅ `v0.1.x` | Resource types to block in browser mode (default `image` / `media` / `font`; `False` blocks nothing) |
| `session_id` | `str` | ✅ `v0.1.x` | Bind the request to a dedicated browser context (cookies & storage) kept for the whole crawl |
| `playwright_wait_until` | `str` | ✅ `v0.1.x` | Navigation stop condition for this request: `load` / `domcontentloaded` / `networkidle` / `commit` |
| `playwright_wait_for` | `str` | ✅ `v0.1.x` | CSS selector that must appear before the rendered HTML is captured |
| `download_slot` | `str` | ✅ `v0.1.x` | Share one concurrency / delay slot between requests (default: one slot per hostname) |
| `dont_retry` | `bool` | ✅ `v0.1.x` | Skip the built-in retry middleware for this request |
| `playwright_timeout` | `int` | ✅ `v0.2.x` | Per-request browser time budget in **seconds**; navigation, waits, page actions and screenshots share it (default `PLAYWRIGHT_PAGE_TIMEOUT = 30`) |
| `playwright_screenshot` | `bool \| dict` | ✅ `v0.2.x` | Capture a page screenshot (`True`, or options of `Page.screenshot()`); the PNG bytes land in `response.meta["playwright_screenshot"]` |
| `playwright_screenshot_path` | `str` | ✅ `v0.2.x` | Write the screenshot to this path; when it names a directory the file name is hashed from the URL and the path ends up in `response.meta["playwright_screenshot_file"]` |
| `playwright_proxy` | `str` | ✅ `v0.2.x` | Bind a proxy to the browser context created for this request (fixed when the context is first created) |
| `playwright_cookies` | `dict \| list` | ✅ `v0.2.x` | Browser cookies for this request; it gets a one-off context so they do not leak into other sessions |
| `playwright_page_action` | `callable \| dict \| list` | ✅ `v0.2.x` | Page actions before the HTML is captured: a callable receiving the page, or declarative steps (`click` / `fill` / `press` / `scroll` / `wait_for` / `wait`) |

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
DUPEFILTER_CLASS = "aiofox.dupefilters.RedisDupeFilter"

# Redis connection
REDIS_URI = "redis://localhost:6379"
QUEUE_KEY = "%(spider)s:requests"
REDIS_WORKER_TTL = 30                 # seconds without a heartbeat before a worker counts as dead
REDIS_INFLIGHT_TIMEOUT = 600          # seconds a request may stay in flight before it is handed back
```

Run the same spider on multiple machines pointing at the same Redis server to consume the queue together. A request taken from the queue stays in flight until its result is processed; when a worker dies, its in-flight requests go back to the queue and the surviving workers pick them up.

To split a crawl between nodes instead of sharing one queue, each node takes one shard (`-s SHARD_ID=0`, `-s SHARD_ID=1`, …) and every request goes to the queue of its shard, found from the request alone:

```python
SCHEDULER = "aiofox.core.scheduler.redis.ShardedRedisScheduler"
DUPEFILTER_CLASS = "aiofox.dupefilters.RedisDupeFilter"   # one filter for every node
SHARD_COUNT = 3            # the same on every node
SHARD_BY = "domain"        # a host always belongs to one node; "request" spreads the pages
NODE_STATUS_ENABLED = True # `aiofox nodes` shows what each node has done
```

See [Distributed Sharding & Node Status](https://github.com/izetaiota/Aiofox/blob/main/doc/distributed.md) (in Chinese).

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

### Middlewares, Caching & Crawl Resume

```python
# Opt-in downloader middlewares (all registered in DOWNLOADER_MIDDLEWARES_BASE,
# each off until its setting turns it on)
REDIRECT_ENABLED = True                     # follow redirects in the engine
COOKIES_ENABLED = True                      # remember cookies and send them back
HTTPCACHE_ENABLED = True                    # serve repeated requests from disk
HTTPERROR_ENABLED = True                    # drop responses with disallowed status codes
DEFAULT_HEADERS = {"Accept-Language": "zh-CN,zh;q=0.9"}
USER_AGENT = ["Mozilla/5.0 …", "Mozilla/5.0 …"]   # str, list (picked per domain) or callable

# Send pages that turn out to need JavaScript to the browser automatically
AUTO_BROWSER_ENABLED = True

# Crawl resume: queue, in-flight requests and fingerprints survive Ctrl+C
JOBDIR = "crawl-state/my_spider"            # directory for the crawl state
SHUTDOWN_TIMEOUT = 10                       # seconds spiders get to close on Ctrl+C / SIGTERM
```

### Proxy Pool, Ban Detection & Metrics

```python
# Proxy pool: every request gets a proxy, swapped at once when the connection fails
PROXY_POOL_ENABLED = True
PROXY_LIST = ["127.0.0.1:7890", "user:pass@10.0.0.1:8080", "socks5://10.0.0.2:1080"]
PROXY_STRATEGY = "round_robin"              # or random / fastest
PROXY_HEALTHCHECK_URL = "https://example.com/ping"   # proxies that keep failing are dropped

# Mark the responses that show the site refused the request, and fetch them again another way
BAN_DETECTION_ENABLED = True
BAN_STATUS_CODES = [403, 429]
BAN_PATTERNS = ["captcha", "verify you are human"]
BAN_ACTION = "proxy"                        # none / retry / proxy / browser
BAN_MAX_DIVERT = 1

# Runtime metrics are always collected on crawler.metrics; this also serves them
PROMETHEUS_ENABLED = True                   # http://127.0.0.1:8080/metrics
```

### Storing Items in a Database

```python
# pip install "aiofox[mongodb]"; MySQL works the same with MySQLPipeline and MYSQL_* settings
ITEM_PIPELINES = {"aiofox.libs.pipelines.MongoPipeline": 300}
MONGO_URI = "mongodb://127.0.0.1:27017"
MONGO_DATABASE = "aiofox"
MONGO_UNIQUE_KEY = "url"                    # one document per URL: a later item replaces the earlier one
```

Items are written in batches (`MONGO_BATCH_SIZE`, `MONGO_FLUSH_INTERVAL`); a batch the database does not take is kept and tried again, and what is still not written when the crawl ends is said in the log ([guide, in Chinese](https://github.com/izetaiota/Aiofox/blob/main/doc/databases.md)).

### Plugins

```python
# A plugin is a package of its own; naming its class here is what turns it on
PLUGINS = {"aiofox_demo.Plugin": 0}
DEMO_HEADER = "2"                 # what the project gives wins over the plugin's default
```

`aiofox newplugin demo` creates the package this names (a downloader middleware, an item pipeline and their settings); `aiofox plugins` lists what each installed plugin adds. Whatever a plugin stores has the `addon` priority, below the project's settings, so a project can override any of it or switch one of its components off ([guide, in Chinese](https://github.com/izetaiota/Aiofox/blob/main/doc/plugins.md)).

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

The full documentation lives in [`doc/`](https://github.com/izetaiota/Aiofox/tree/main/doc/):

| Document | Description |
|---|---|
| [Documentation Index (中文)](https://github.com/izetaiota/Aiofox/blob/main/doc/README_ZH.md) | Central documentation hub |
| [English Overview](https://github.com/izetaiota/Aiofox/blob/main/doc/README_EN.md) | English summary and quick links |
| [Quick Start & CLI](https://github.com/izetaiota/Aiofox/blob/main/doc/quickstart.md) | Installation, CLI commands, `aiofox.cfg`, Spider / Request / Response API |
| [Architecture](https://github.com/izetaiota/Aiofox/blob/main/doc/architecture.md) | Async data flow, dependency injection, `task_beat` / `heart_beat`, backpressure |
| [Settings Reference](https://github.com/izetaiota/Aiofox/blob/main/doc/settings.md) | All settings with priorities and `AIOFOX_*` environment variables |
| [Core Components](https://github.com/izetaiota/Aiofox/blob/main/doc/components.md) | HTTP backends, schedulers, dupefilter, middlewares, `Item` model, pipelines, extensions, signals, logging |
| [Crawl Resume & Redis](https://github.com/izetaiota/Aiofox/blob/main/doc/persistence.md) | Graceful shutdown on Ctrl+C, `JOBDIR` resume on one machine, Redis queue with acknowledgements and in-flight recovery, `RedisDupeFilter` |
| [Distributed Sharding & Node Status (中文)](https://github.com/izetaiota/Aiofox/blob/main/doc/distributed.md) | `ShardedRedisScheduler` (one queue per shard, `SHARD_COUNT` / `SHARD_ID` / `SHARD_BY`), when a node stops, feeding the shards from outside, `NodeStatus` and `aiofox nodes` |
| [Downloader Middlewares & Cache](https://github.com/izetaiota/Aiofox/blob/main/doc/middlewares.md) | The opt-in built-in middlewares: auto browser routing, headers / UA, redirects, cookies, HTTP error filtering, HTTP cache; writing your own |
| [Files & Images Pipelines](https://github.com/izetaiota/Aiofox/blob/main/doc/pipelines.md) | `FilesPipeline` / `ImagesPipeline`, content-hash storage, thumbnails and size filters, `engine.download()` |
| [Database Pipelines (中文)](https://github.com/izetaiota/Aiofox/blob/main/doc/databases.md) | `MongoPipeline` / `MySQLPipeline`: what an item becomes, batches, what happens when a write fails, unique keys, writing a store of your own |
| [Plugins (中文)](https://github.com/izetaiota/Aiofox/blob/main/doc/plugins.md) | `PLUGINS`, the `addon` priority, writing a plugin, `aiofox newplugin`, `aiofox plugins` |
| [Debugging Tools](https://github.com/izetaiota/Aiofox/blob/main/doc/debugging.md) | `aiofox shell`, `aiofox list`, verbose logging, offline snapshots, type checking |
| [Playwright Browser Rendering](https://github.com/izetaiota/Aiofox/blob/main/doc/playwright.md) | Per-request HTTP / browser routing, waits, `session_id` isolation, page actions, screenshots, per-request cookies & proxies, crash recovery |
| [Runtime Metrics & Prometheus](https://github.com/izetaiota/Aiofox/blob/main/doc/metrics.md) | Built-in metrics per spider and domain, `crawler.metrics`, custom metrics, the `/metrics` endpoint |
| [Web UI (中文)](https://github.com/izetaiota/Aiofox/blob/main/doc/webui.md) | `aiofox web`: the pages, how jobs run and end, crawls started elsewhere (`WEB_REPORT_DIR`), login and security, the settings, the API, building the front end |
| [Proxy Pool & Ban Detection](https://github.com/izetaiota/Aiofox/blob/main/doc/anti-block.md) | Proxy sources and strategies, swapping and health checks, ban rules and the ways out of a refused response, fingerprint settings |
| [Local Capture + Images Pipeline (中文)](https://github.com/izetaiota/Aiofox/blob/main/doc/capture-pipeline.md) | Data behind a client-signed API that neither the HTTP handlers nor the browser can reach: the real client makes the requests, a local `mitmproxy` records the JSON, and `ImagesPipeline` downloads the pictures; what the framework does and does not do in it |
| [Practical Examples](https://github.com/izetaiota/Aiofox/blob/main/doc/examples.md) | POST requests, the proxy pool, built-in retry, Item model and JSONL/CSV export, custom pipelines, JS pages, auto browser routing, HTTP cache, file / image pipelines, crawl resume, Redis producers, a crawl in shards, multi-spider runs |
| [API Reference](https://github.com/izetaiota/Aiofox/blob/main/doc/api-reference.md) | `Settings`, `StatsCollector`, queues, `JobDir`, media pipelines, snapshot helpers, `call_grace_instance`, `aiofox.utils` |
| [FAQ & Troubleshooting](https://github.com/izetaiota/Aiofox/blob/main/doc/faq.md) | Redis callback rules, empty `start_urls`, `custom_settings` scope, `Settings.freeze`, resume after Ctrl+C, unencodable requests, files not downloading, performance |
| [Migration from aioscpy](https://github.com/izetaiota/Aiofox/blob/main/doc/migrate-from-aioscpy.md) | Rename mapping, step-by-step migration, Python 3.12 changes |
| [Testing & Contributing](https://github.com/izetaiota/Aiofox/blob/main/doc/testing-and-contributing.md) | Unit tests, coverage, profiling, type checking, ruff, the front end's checks and build, GitHub Actions, PEP 621 packaging, the Docker image |
| [Contributing](https://github.com/izetaiota/Aiofox/blob/main/CONTRIBUTING.md) | Development setup, the checks to run, writing tests and documentation, pull requests |
| [Roadmap](https://github.com/izetaiota/Aiofox/blob/main/ROADMAP.md) | Versioned roadmap (`v0.1.x` MVP → `v1.0.0`) & design tradeoffs |
| [Gap Analysis & Backlog (中文)](https://github.com/izetaiota/Aiofox/blob/main/doc/gap-analysis.md) | Competitor gap analysis (Scrapy / Crawlee / scrapy-playwright / aioscpy), code-verified status, P1–P6 priorities, known defects |
| [Changelog](https://github.com/izetaiota/Aiofox/blob/main/CHANGELOG.md) | Release history |

## 🧪 Testing

```shell
python -W default -m tests.run_tests
```

The suite runs 917 tests (about thirteen minutes); the end-to-end crawls dominate the runtime because each waits for the engine's 5-second idle heartbeat. The browser tests skip themselves unless the optional extra and a browser binary are installed (`pip install "aiofox[playwright]" && python -m playwright install chromium`), as do the Redis tests without `fakeredis` and the image-pipeline tests without Pillow (`pip install "aiofox[dev]"` installs both).

Type check the package with (configuration in `pyproject.toml` under `[tool.mypy]`):

```shell
pip install "aiofox[dev]"
python -m mypy
```

See [Testing & Contributing](https://github.com/izetaiota/Aiofox/blob/main/doc/testing-and-contributing.md) for coverage, end-to-end smoke tests, and profiling.

## ⚠️ Important Notes

1. Browser requests go through the same downloader middlewares as HTTP requests (retry, stats, adaptive concurrency, HTTP cache; redirects are handled by the browser itself), but a `Request`'s own headers and body are not forwarded to the browser — its user agent comes from `PLAYWRIGHT_USER_AGENT`, and cookies / proxies go through `meta["playwright_cookies"]` / `meta["playwright_proxy"]`.
2. Browser rendering is far more resource-intensive than plain HTTP; keep its concurrency low.
3. Anti-block components only improve success rates and cannot guarantee bypassing every protection layer.
4. Use this project only for lawful public-data collection and comply with the target site's `robots.txt` and applicable laws.

## 🤝 Contributing & Acknowledgements

Issues and pull requests are welcome. [CONTRIBUTING.md](https://github.com/izetaiota/Aiofox/blob/main/CONTRIBUTING.md) says how to set up a development environment, which checks to run, how tests and documentation are written, and what a pull request should look like.

Aiofox stands on the shoulders of these excellent open-source projects:

- [aioscpy](https://github.com/ihandmine/aioscpy) — upstream project
- [Scrapy](https://github.com/scrapy/scrapy)
- [aiohttp](https://github.com/aio-libs/aiohttp/)
- [httpx](https://github.com/encode/httpx)
- [loguru](https://github.com/Delgan/loguru)
- [Art Design Pro](https://github.com/Daymychen/art-design-pro) — the open-source template the Web UI is built on (MIT; see `web/NOTICE`)

## License

[MIT](https://github.com/izetaiota/Aiofox/blob/main/LICENSE) © 2022 ihandmine, 2026 izetaiota

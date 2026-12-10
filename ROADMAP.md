# Aiofox Roadmap

> **Aiofox — Hybrid HTTP & Playwright Scraping Framework**
>
> An asyncio-native Python scraping framework built on an **HTTP-first** principle: fast lightweight HTTP requests by default, with an on-demand Playwright browser pool for dynamic pages. Rather than replicating Scrapy's entire legacy ecosystem, Aiofox focuses on clean, high-throughput **hybrid scraping**.

[README](./README.md) • [中文文档](./doc/README_ZH.md) • [Changelog](./CHANGELOG.md)

---

## Version Overview

| Track | Target | Focus |
|---|---|---|
| `v0.1.0` | Baseline | Package rebrand (`aioscpy` → `aiofox`), Python 3.12+ upgrade, modern HTTP/Redis/logging foundations & documentation |
| `v0.1.x` | MVP (shipped in `v0.2.0`) | End-to-end **hybrid HTTP + Playwright** loop, duplicate filter, domain concurrency slots, retry, Item/export & streamlined CLI |
| `v0.2.x` | Stable Beta (`v0.2.0`, released 2026-12-04) | Reliability for small-to-medium production: crawl resume, Redis dupe filter, built-in opt-in middlewares & HTTP cache, Playwright interaction helpers, media pipelines, `aiofox shell`, full typing; the MongoDB / MySQL pipelines came after it and ship in `v1.0.0` |
| `v0.3.x` | Ecosystem & Advanced (`v0.3.0`, released 2026-12-07) | Production-ready building blocks: connection reuse in the HTTP handlers, runtime metrics + Prometheus endpoint, proxy pool with health checks, ban detection with diversions, fingerprint settings, CI, Dockerfile & more examples |
| `v0.4.x` | Web UI (shipped in `v1.0.0`, released 2026-12-11) | `aiofox web`: start, watch and stop a project's crawls from the browser, with crawls started elsewhere reporting in; built on Art Design Pro, shipped inside the package |
| `v1.0.0` | Production & Ecosystem (`v1.0.0`, released 2026-12-11) | Distributed sharding, pluggable cache backends, refined AutoThrottle & community templates |

---

## ✅ Completed Baseline｜v0.1.0

Already shipped in the current codebase:

- [x] Python 3.12+ asyncio core engine (`anyio`, batched `task_beat`, periodic `heart_beat` GC, downloader/scraper backpressure)
- [x] 5 pluggable HTTP backends (`httpx >= 0.28`, `aiohttp >= 3.10`, `requests`, `curl_cffi`, `pyhttpx`) with per-request `proxy` & `TLS_CIPHERS`
- [x] Plugin-style Middleware, Item Pipeline, Extension & 14-Signal architecture + lightweight DI (`call_grace_instance`)
- [x] Distributed `RedisScheduler` (`redis.asyncio` ZSET priority queue) + synchronous Redis producer queue & RabbitMQ queue utility
- [x] `AdaptiveConcurrencyMiddleware` (runtime slot decoupling landed with the `v0.1.x` work below)
- [x] PEP 621 `pyproject.toml`, `CHANGELOG.md`, 30 passing unit tests, and full `doc/` suite (Quick Start, Architecture, Settings, Components, Examples, API Reference, FAQ, Migration)

---

## 🟢 MVP｜v0.1.x

**Goal:** Run a complete hybrid HTTP / Playwright crawl inside a single `Spider`, with reliable basic scheduling, duplicate filtering, retries, and structured data export.

> **Status (2026-12-04):** shipped in `v0.2.0`. What shipped is listed in the [Changelog](./CHANGELOG.md); the browser pipeline is documented in [doc/playwright.md](./doc/playwright.md). Requests opt in explicitly with `meta["playwright"] = True`; the automatic HTTP-to-browser routing rule landed with `v0.2.x` below.

### Core Hybrid Scheduler (Differentiated Feature)
- [x] **Browser pool reuse & automatic recycle**: manage long-lived Playwright browser instances and recycle idle/over-used contexts without frequent cold starts; isolate browser concurrency from the HTTP slot so slow page renders never block HTTP throughput
- [x] **Unified request routing**: route requests via `meta["playwright"] = True` (HTTP by default)
- [x] **Default resource blocking**: block `image` / `media` / `font` in browser mode by default (override per request via `meta["playwright_block_resources"]`)
- [x] **Session isolation**: bind requests via `meta["session_id"]` to isolated browser contexts (independent cookies & storage)
- [x] **Resilient exception handling**: capture browser crashes (auto-recreate pool instance), page timeouts, and clean task fallback

### Basic Scheduler & Flow Control
- [x] **In-memory duplicate filter** (`MemoryDupeFilter`): wire `Request.dont_filter` and URL/method/body fingerprinting into the scheduler
- [x] **Per-domain concurrency slots**: refactor single global downloader slot into `dict[domain, Slot]` with per-domain concurrency & delay limits
- [x] **Built-in retry mechanism**: `RetryMiddleware` distinguishing retryable errors (timeout, connection error, 5xx, 429) with exponential backoff
- [x] **Mutable runtime concurrency**: decouple dynamic concurrency updates (`AdaptiveConcurrencyMiddleware`) from frozen `Settings`

### Data Model & Export
- [x] **Item model**: lightweight `Item` definition with basic field validation (while remaining compatible with plain `dict`)
- [x] **Built-in export pipelines**: JSONL & CSV exporters wired directly to CLI `-o` / `-O` / `-t`

### Minimal CLI
- [x] Add concise `aiofox new` (project template alias for `startproject`) and `aiofox run` (auto-detect project spider name or standalone `.py` file), retaining existing `startproject` / `crawl` / `runspider` for backward compatibility — shipped as `aiofox/commands/new.py` and `aiofox/commands/run.py`

### Documentation & Examples
- [x] Add `doc/playwright.md` and two end-to-end runnable examples: **static HTTP page** + **SPA dynamic page** — shipped as `doc/playwright.md`, `example/single_quotes.py` (static HTTP) and `example/hybrid_quotes.py` (static and JS pages in one spider)

---

## 🟡 Stable Enhancement｜v0.2.x

**Goal:** Production-ready reliability and developer ergonomics for small-to-medium workloads.

> **Status (2026-12-04, updated 2026-12-10):** everything below shipped in `v0.2.0`, except the MongoDB / MySQL pipelines, which came later and ship in `v1.0.0`. What shipped is listed in the [Changelog](./CHANGELOG.md); the guides are [doc/persistence.md](./doc/persistence.md), [doc/middlewares.md](./doc/middlewares.md), [doc/pipelines.md](./doc/pipelines.md), [doc/databases.md](./doc/databases.md) and [doc/debugging.md](./doc/debugging.md).

### Persistence & Resume
- [x] `RedisDupeFilter` (pairing with existing `RedisScheduler`) — shared fingerprints across workers, `DUPEFILTER_KEY` / `DUPEFILTER_TIMEOUT`
- [x] Task status persistence and resume crawl after interruption — `Ctrl+C` / `SIGTERM` close spiders the normal way; `JOBDIR` resumes on one machine; the Redis queue acknowledges requests and gives a dead worker's in-flight requests back to the queue (`REDIS_WORKER_TTL` / `REDIS_INFLIGHT_TIMEOUT`)

### Middleware & Caching
- [x] Built-in opt-in request/response helper middlewares: UA / header rotation (a list value is picked per domain and kept), redirect following with cross-host credential stripping, HTTP error status filtering, cookies, and auto-routing of pages that need JavaScript to the browser — registered in `DOWNLOADER_MIDDLEWARES_BASE`, each off until its setting turns it on
- [x] Opt-in local development cache (`HTTPCACHE_ENABLED = False` by default) to avoid re-fetching or re-rendering during parser development — rendered pages are cached too; the policy class is the cache hook
- [x] `engine.download(request, spider)`: a direct download through every downloader middleware, bypassing the scheduler

### Browser Capabilities
- [x] Page interaction wrappers (`playwright_screenshot`, `playwright_screenshot_path`, `playwright_page_action`: click, scroll, form fill, press, wait) and a per-request browser time budget (`playwright_timeout`, shared by navigation, waits, actions and the screenshot). Waiting for a selector (`playwright_wait_for`) and the navigation stop condition (`playwright_wait_until`) shipped with `v0.1.x`
- [x] Basic browser fingerprint configuration (`PLAYWRIGHT_USER_AGENT`, viewport, locale, timezone, extra context arguments, `playwright_cookies`)
- [x] Per-request browser proxy binding (`playwright_proxy`; fixed on a `session_id` context once created)

### Pipeline Extensions
- [x] File / image download pipeline (content-hash storage, so equal content is stored once; thumbnails and size filters with Pillow)
- [x] Pipelines for MongoDB and MySQL — shipped in `v1.0.0`: `MongoPipeline` / `MySQLPipeline` (optional extras `aiofox[mongodb]` / `aiofox[mysql]`) write items in batches, keep a batch the database does not take for the next try, and store one record per value of a unique key; see [doc/databases.md](./doc/databases.md)

### Debugging & Engineering Quality
- [x] Interactive debug shell (`aiofox shell`) and `aiofox list`
- [x] Request snapshot & verbose request/response inspection logging (`SNAPSHOT_DIR`, `VERBOSE_LOGGING`)
- [x] Complete Python 3.12 type annotations across `aiofox/`, shipped with `py.typed` and checked by mypy (0 errors, configuration in `pyproject.toml`)
- [x] Integration test suite on a local HTTP server, including real-browser Playwright tests (skipped when no browser is installed)

---

## 🔵 Ecosystem & Advanced｜v0.3.x ~ v1.0.0

**Goal:** Align with mainstream production scraping expectations while keeping the core lean.

> **Status (2026-12-07, updated 2026-12-11):** the items below shipped in `v0.3.0` (released 2026-12-07), together with connection reuse in the HTTP handlers (`DOWNLOAD_KEEP_ALIVE`, `DOWNLOAD_TLS_VERIFY`) that came out of it; the parts marked as shipped in `v1.0.0` came after it and are out since 2026-12-11 — in Community & Deployment, where no item says so, that is the Redis shards example, the front end check of CI, the English contributing guide and the shards compose file. What shipped is listed in the [Changelog](./CHANGELOG.md); the guides are [doc/anti-block.md](./doc/anti-block.md), [doc/metrics.md](./doc/metrics.md), [doc/webui.md](./doc/webui.md), [doc/distributed.md](./doc/distributed.md), [doc/plugins.md](./doc/plugins.md), [doc/middlewares.md](./doc/middlewares.md) and [doc/databases.md](./doc/databases.md).

### Anti-Crawling & Proxy Pool
- [x] Proxy pool (`http` / `socks5` / `socks5h`; `https` proxies depend on the HTTP library) with health checks, auto-eviction of dead proxies, and rotation (`PROXY_POOL_ENABLED`)
- [x] Extended fingerprint configuration integration: the browser `curl_cffi` imitates (`CURL_IMPERSONATE`), scripts run in every browser context (`PLAYWRIGHT_INIT_SCRIPTS`) — configuration integration only, **no built-in captcha bypass**; shipped in `v1.0.0`: a request that imitates a browser goes with that browser's own `User-Agent` and client hints (`CURL_IMPERSONATE_USER_AGENT`), see [doc/anti-block.md](./doc/anti-block.md) §3.1
- [x] Anti-crawl detection markers (status codes, body patterns, CSS selectors, a spider hook) and the ways out of a refused response: later, through another proxy, in the browser, or whatever the spider's `handle_ban` returns (`BAN_DETECTION_ENABLED`)

### Observability
- [x] Structured runtime metrics: attempts, responses, failures, per-domain latency, Item outcomes, downloader gauges
- [x] Optional Prometheus metrics exporter (`PROMETHEUS_ENABLED`) & CLI progress stats (`LogStats` with the failed-request count)
- [x] Web UI (`aiofox web`): start, watch and stop a project's crawls from the browser — a live log, the latest items, counts and a progress chart per crawl — and see crawls started elsewhere once the project sets `WEB_REPORT_DIR`; shipped in `v1.0.0` inside the package rather than as a plugin

### Distributed Crawling
- [x] Multi-node task sharding and status synchronization built on minimal `BaseQueue` / `BaseDupeFilter` abstractions — shipped in `v1.0.0`: `ShardedRedisScheduler` keeps one queue per shard on the same Redis and every node sends the requests it finds to the queue of their shard, found from the request alone (by host with `SHARD_BY = 'domain'`, by fingerprint with `'request'`), on the existing Redis queue and the shared `RedisDupeFilter`; the `NodeStatus` extension and `aiofox nodes` show what each node has done; see [doc/distributed.md](./doc/distributed.md)

### Community & Deployment
- [x] Expanded scenario examples: login flows, pagination, AJAX APIs, proxy pools, distributed setups (`example/login_quotes.py`, `example/ajax_quotes.py`, `example/proxy_pool_quotes.py`, `example/redis_workers/`, `example/redis_shards/`)
- [x] GitHub Issue & PR templates, CI workflows (unittest, lint, build checks, the front end rebuilt and compared with what is committed)
- [x] A contributing guide in English (`CONTRIBUTING.md`): development setup, the checks, writing tests and documentation, pull requests — the same conventions as [doc/testing-and-contributing.md](./doc/testing-and-contributing.md), in Chinese
- [x] Official Dockerfile and deployment examples (`Dockerfile`, `deploy/docker-compose.yml`, `deploy/docker-compose.shards.yml`)

### Extra Features
- [x] Pluggable cache backends (local disk / Redis) — shipped in `v1.0.0`: `CacheStorage` is the hook, `FileSystemCacheStorage` and `RedisCacheStorage` ship; see [doc/middlewares.md](./doc/middlewares.md) §7
- [x] Refined AutoThrottle (adaptive delay & concurrency based on latency) — shipped in `v1.0.0`: `AutoThrottleMiddleware` paces every domain by the latency of its own responses and slows down at once on a refusal; see [doc/middlewares.md](./doc/middlewares.md) §10
- [x] Third-party middleware & pipeline plugin templates — shipped in `v1.0.0`: a project turns a plugin on by naming it in `PLUGINS`, `aiofox newplugin` creates a plugin package from a template and `aiofox plugins` lists the plugins installed and what each of them adds; see [doc/plugins.md](./doc/plugins.md)

---

## ⚠️ Design Tradeoffs

- **Keep async simple**: do not mechanically copy Scrapy's entire legacy ecosystem
- **HTTP first**: browser rendering is strictly an on-demand auxiliary capability
- **Ethical & transparent anti-block boundaries**: no built-in captcha solver or Cloudflare bypass; provide detection hooks, diversion, and fingerprint configuration only
- **Stability over flashiness**: ship rock-solid core scheduling and clean error recovery before adding advanced features

---

## 📋 Open Questions for Discussion

1. **Default cache behavior** *(resolved)*: caching stays **opt-in (`False` by default)**; one flag turns it on for development, and `HTTPCACHE_STORAGE` chooses where the responses are kept (disk, Redis, or a class of your own)
2. **Web UI packaging** *(resolved)*: the Web UI ships inside the package as `aiofox web`, not as a plugin or an extra — its server is `aiohttp`, already a core dependency, and its pages are committed built, so the core gains no dependency; a plugin would have needed a second distribution and a stable internal API to plug into.
3. **Distributed backend boundary** *(resolved)*: stays built-in **Memory + Redis** behind the minimal `BaseQueue` / `BaseDupeFilter` interfaces — sharding is several Redis queues of one crawl on those same interfaces; a Kafka / RabbitMQ / SQL backend is left to a queue and a dupefilter class of your own, and `aiofox.queue.shards` still says which shard a request belongs to

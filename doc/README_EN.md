![Aiofox](./images/aiofox-logo.svg)

# Aiofox

A fast, high-level asynchronous web crawling and scraping framework built on Python 3.12+ `asyncio`.

English | [中文文档中心](./README_ZH.md) | [Project README](../README.md) | [Roadmap](../ROADMAP.md) | [Changelog](../CHANGELOG.md)

---

## Overview

Aiofox is derived from [ihandmine/aioscpy](https://github.com/ihandmine/aioscpy) and modernized for **Python 3.12+** and current async HTTP/Redis libraries. It combines a familiar Scrapy-style API with an asyncio-native execution engine.

### Core Capabilities (Available Now)

- **Python 3.12+ Asyncio Engine**: Powered by `asyncio` + `anyio`, with batched scheduling (`task_beat`), periodic garbage collection (`heart_beat`), and downloader/scraper backpressure protection.
- **Scrapy-like Developer Experience**: `Spider`, `Request` / `FormRequest` / `JsonRequest`, `TextResponse` (CSS / XPath / `follow` / `follow_all` / `await response.json`), Downloader Middlewares, Item Pipelines, Extensions, and 15 Signals.
- **Multiple HTTP Backends**: Built-in `httpx` (default, compatible with `httpx >= 0.28`), `aiohttp` (`>= 3.10`), `requests`, `curl_cffi`, and `pyhttpx` handlers with per-request proxy and TLS cipher/impersonation options.
- **Distributed Crawling**: Built-in `RedisScheduler` backed by `redis.asyncio` ZSET priority queues, plus standalone synchronous Redis and RabbitMQ queue utilities.
- **Adaptive Concurrency**: Built-in `AdaptiveConcurrencyMiddleware` adjusting concurrency dynamically based on response latency.
- **Hybrid HTTP + Playwright Rendering**: Requests flagged with `meta["playwright"] = True` are rendered by a pooled browser (optional extra) with `session_id` context isolation, resource blocking, wait strategies and automatic browser restart; every other request keeps going through the HTTP downloader.
- **Built-in Reliability**: Per-domain concurrency slots, `RetryMiddleware` (exponential backoff, honours `Retry-After`) and `MemoryDupeFilter` request deduplication.
- **Item Model & Feed Export**: Declarative `Item` / `Field` with validation, and JSON Lines / CSV export through `-o` / `-O` / `-t` or the `FEEDS` setting.
- **Lightweight Dependency Injection**: Automatic `self.di` and `loguru` logger injection with console Unicode icon auto-detection (`LOG_ICON` / `LOG_FILE_ICON`).

### Planned Roadmap

- Playwright interaction wrappers (click / scroll / screenshots), per-context proxy binding, `RedisDupeFilter` and crawl resume.
- Optional anti-block toolkit (proxy pool with health checks, isolated session pool, smart exponential retry).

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
pip install "aiofox[rabbitmq]"     # RabbitMQ queue support (pika)
pip install "aiofox[all]"          # All optional HTTP & queue dependencies
pip install "aiofox[playwright]"   # JS page rendering; afterwards run: playwright install chromium
```

---

## Quick Start

### Project Mode

```shell
aiofox startproject myproject
cd myproject
aiofox genspider myspider
aiofox crawl myspider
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

### Mixing HTTP and Browser Requests

Add `meta["playwright"] = True` to the requests that need JavaScript; the rest of the spider is unchanged:

```python
from aiofox.http import Request

    async def start_requests(self):
        # the listing is rendered by a script, so it goes through the browser
        yield Request(self.start_urls[0], meta={"playwright": True})
```

See [Playwright Browser Rendering (中文)](./playwright.md) and the runnable `example/hybrid_quotes.py`.

Run tests:

```shell
python -W default -m tests.run_tests
```

---

## Full Documentation (Chinese)

- [Documentation Index](./README_ZH.md)
- [Quick Start, CLI & Development Guide](./quickstart.md)
- [Architecture & Internals](./architecture.md)
- [Settings Reference (all 76 settings)](./settings.md)
- [Core Components (Handlers, Schedulers, Middlewares, Pipelines, Signals, Logging)](./components.md)
- [Playwright Browser Rendering](./playwright.md)
- [Practical Examples](./examples.md)
- [API & Utilities Reference](./api-reference.md)
- [FAQ & Troubleshooting](./faq.md)
- [Migration from aioscpy & Python 3.12 Upgrade](./migrate-from-aioscpy.md)
- [Testing & Contributing](./testing-and-contributing.md)
- [Gap Analysis & Engineering Backlog（差距分析与优化路线）](./gap-analysis.md)

---

## License & Acknowledgements

Licensed under the [MIT License](../LICENSE). Originally forked from [ihandmine/aioscpy](https://github.com/ihandmine/aioscpy) and inspired by [Scrapy](https://github.com/scrapy/scrapy), [httpx](https://github.com/encode/httpx), [aiohttp](https://github.com/aio-libs/aiohttp/), and [loguru](https://github.com/Delgan/loguru).

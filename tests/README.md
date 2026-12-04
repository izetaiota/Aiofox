# Aiofox Tests

This directory contains the unit and end-to-end tests for the Aiofox framework.

## Running the Tests

To run all tests, use the following command from the project root:

```bash
python -W default -m tests.run_tests
```

The end-to-end crawls dominate the runtime: each of them waits for the
engine's 5-second heartbeat to notice idleness. To run a single module:

```bash
python -W default -m unittest tests.test_downloader_slots -v
```

### Optional dependencies

Some tests skip themselves when an optional dependency is missing:

- **Browser tests** (`TestHybridCrawlWithBrowser`, `TestLateMarkupWithBrowser`,
  `TestPageActionsWithBrowser` and `TestPageOptionsWithBrowser` in
  `test_crawl_e2e.py`, `TestBrowserCacheEndToEnd` and `TestAutoRoutingEndToEnd`
  in `test_middlewares_e2e.py`, and one shell test in `test_debugging.py`) need
  the extra and a browser binary:

  ```bash
  pip install "aiofox[playwright]"
  python -m playwright install chromium
  ```

- **Redis tests** (`TestRedisQueue`, `TestRedisScheduler` and
  `TestRedisDupeFilter` in `test_redis_scheduler.py`) run on an in-memory
  Redis and need `fakeredis[lua]` for the Lua scripts.
- **Image pipeline tests** (`TestImagesPipeline` in `test_files_pipeline.py`)
  need Pillow for the thumbnail and size-filter cases.
- **Type checking** (`TestMypy` in `test_type_annotations.py`) runs
  `python -m mypy` when mypy is installed.

`pip install "aiofox[dev]"` installs fakeredis, Pillow and mypy together.
Everything else passes without the optional dependencies
(`test_playwright_pool.py` replaces Playwright with fakes that follow the same
async API).

## Test Files

- `test_engine_memory_management.py`: Tests for the memory management optimizations in the ExecutionEngine.
- `test_engine_task_beat.py`: Tests for the task beat optimizations in the ExecutionEngine.
- `test_engine_request_tracking.py`: The engine keeps a request "in progress" until its result is processed — a request popped from the queue is released only after the scraper is done with its response (or its download failure), which is what lets a persistent scheduler give unfinished requests back when the spider closes.
- `test_httpx_handler.py`: Tests for the improved error handling in the HttpxDownloadHandler.
- `test_adaptive_concurrency.py`: `AdaptiveConcurrencyMiddleware` latency statistics, concurrency bounds and the `Downloader.set_total_concurrency()` integration on frozen settings.
- `test_py312_upgrade.py`: Regression tests for Python 3.12 compatibility, packaging, CLI, and core upgrades.
- `test_downloader_slots.py`: Per-domain download slots, the separate browser slot and page cap, `download_slot` grouping, slot pacing, runtime concurrency changes, request routing and the `DOWNLOAD_HANDLER` setting.
- `test_dupefilter.py`: Request fingerprints, `MemoryDupeFilter` and the scheduler's use of it (`dont_filter`, stats, logging).
- `test_retry_middleware.py`: `RetryMiddleware` retries for HTTP codes and exceptions, exponential backoff, `Retry-After`, give-up rules and the retry request's metadata.
- `test_playwright_pool.py`: `BrowserPool` and `PlaywrightDownloadHandler` against a fake Playwright: reuse and recycling, crash relaunch, session contexts, resource blocking, waits, error mapping, the fingerprint settings, page actions (click / fill / press / scroll / wait), screenshots, per-request cookies and proxies, and the `playwright_timeout` time budget.
- `test_feed_export.py`: `Item` / `Field` validation, the JSON Lines and CSV exporters, `FeedExporter` and the CLI feed options.
- `test_cli_commands.py`: `aiofox new`, `aiofox run`, and the `-L` / `--logfile` / `--nolog` logging options.
- `test_queue_convert.py`: Requests keep what they carry when they go through a scheduler queue (`Request` / `FormRequest` / `JsonRequest` round trip).
- `test_redis_scheduler.py`: The Redis queue, `RedisScheduler` and `RedisDupeFilter` on an in-memory Redis (`fakeredis[lua]`): pop moves requests to per-worker in-flight sets and Lua scripts give back those of dead workers; connection settings from `REDIS_URI` / `REDIS_TCP`.
- `test_jobdir.py`: The crawl state of the in-memory scheduler under `JOBDIR`: queue, in-flight requests and seen fingerprints survive an interruption, state is written atomically, a finished crawl clears it, and the next run with the same `JOBDIR` resumes (`start_requests()` is skipped).
- `test_graceful_shutdown.py`: SIGINT / SIGTERM close open spiders the normal way: in-flight requests go back to the scheduler, `finish_reason` is `shutdown`, and a persistent crawl state is written instead of cancelling the tasks.
- `test_builtin_middlewares.py`: The built-in downloader middlewares, each built the way the middleware manager builds it: header helpers, the opt-in behaviour, `DefaultHeaders`, `UserAgent`, `Redirect`, `HttpError`, `Cookies`, auto browser routing (`HybridRouting`), the HTTP cache (including custom policies and storages), download error mapping and ignored requests.
- `test_middlewares_e2e.py`: Full crawls through the built-in middlewares against the local HTTP server: redirects, cookies, request headers, HTTP errors, the cache (including a rendered page served from cache), and auto routing.
- `test_files_pipeline.py`: The files and images pipelines with a fake downloader standing in for `engine.download`: content-hash storage, `uptodate` reuse, per-URL dedupe, stats, pipeline construction, and thumbnails / size filters (need Pillow).
- `test_debugging.py`: The debugging tools: verbose logging, snapshots (`load_snapshot` round trip, `dont_snapshot`, POST files), `aiofox list`, and `aiofox shell` (`-c`, stdin, the console names, `fetch` / `view` / `await_`, `--snapshot`, `--spider`, exit codes, the engine stopping with the shell).
- `test_type_annotations.py`: Every function in the package annotates its parameters and return values (read from the source, standard library only), plus a mypy run when mypy is installed.
- `test_crawl_e2e.py`: Whole crawls through a real `CrawlerProcess` against a local HTTP server (dedupe, retry, feed export and dropped items, adaptive concurrency, plain callbacks, unencodable requests, `engine.download()`, the media pipelines) plus the real-browser crawls (hybrid, late markup, page actions, cookies / screenshot / timeout / fingerprint).

## Writing New Tests

When writing new tests, follow these guidelines:

1. Create a new test file with a name that clearly indicates what is being tested.
2. Use the `unittest` framework (`unittest.IsolatedAsyncioTestCase` for `async` tests).
3. Use mocks to isolate the code under test; for components that talk to the network or a browser, prefer a fake with the same async API over patching internals.
4. Test both success and failure cases.
5. Add the new test module to `TEST_CASES` in `run_tests.py` (end-to-end tests last) — only classes listed there are run by `python -m tests.run_tests`.

## Test Coverage

To generate a test coverage report, install the `coverage` package:

```bash
pip install coverage
```

Then run the tests with coverage:

```bash
coverage run -m tests.run_tests
```

And generate a report:

```bash
coverage report
```

Or an HTML report:

```bash
coverage html
```

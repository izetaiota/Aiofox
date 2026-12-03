# Aiofox Tests

This directory contains the unit and end-to-end tests for the Aiofox framework.

## Running the Tests

To run all tests, use the following command from the project root:

```bash
python -W default -m tests.run_tests
```

The whole suite takes about 80 seconds: the end-to-end crawls wait for the
engine's 5-second heartbeat to notice idleness. To run a single module:

```bash
python -W default -m unittest tests.test_downloader_slots -v
```

### Browser tests

The two tests that drive a real browser (`TestHybridCrawlWithBrowser` and
`TestLateMarkupWithBrowser` in `test_crawl_e2e.py`) need the optional extra
and a browser binary:

```bash
pip install "aiofox[playwright]"
python -m playwright install chromium
```

Without them these tests are skipped; everything else passes without
Playwright (`test_playwright_pool.py` replaces it with fakes that follow the
same async API).

## Test Files

- `test_engine_memory_management.py`: Tests for the memory management optimizations in the ExecutionEngine.
- `test_engine_task_beat.py`: Tests for the task beat optimizations in the ExecutionEngine.
- `test_httpx_handler.py`: Tests for the improved error handling in the HttpxDownloadHandler.
- `test_adaptive_concurrency.py`: `AdaptiveConcurrencyMiddleware` latency statistics, concurrency bounds and the `Downloader.set_total_concurrency()` integration on frozen settings.
- `test_py312_upgrade.py`: Regression tests for Python 3.12 compatibility, packaging, CLI, and core upgrades.
- `test_downloader_slots.py`: Per-domain download slots, the separate browser slot and page cap, `download_slot` grouping, slot pacing, runtime concurrency changes and request routing.
- `test_dupefilter.py`: Request fingerprints, `MemoryDupeFilter` and the scheduler's use of it (`dont_filter`, stats, logging).
- `test_retry_middleware.py`: `RetryMiddleware` retries for HTTP codes and exceptions, exponential backoff, `Retry-After`, give-up rules and the retry request's metadata.
- `test_playwright_pool.py`: `BrowserPool` and `PlaywrightDownloadHandler` against a fake Playwright: reuse and recycling, crash relaunch, session contexts, resource blocking, waits and error mapping.
- `test_feed_export.py`: `Item` / `Field` validation, the JSON Lines and CSV exporters, `FeedExporter` and the CLI feed options.
- `test_cli_commands.py`: `aiofox new`, `aiofox run`, and the `-L` / `--logfile` / `--nolog` logging options.
- `test_crawl_e2e.py`: Whole crawls through a real `CrawlerProcess` against a local HTTP server (dedupe, retry, feed export, adaptive concurrency, plain callbacks) plus the real-browser crawls.

## Writing New Tests

When writing new tests, follow these guidelines:

1. Create a new test file with a name that clearly indicates what is being tested.
2. Use the `unittest` framework (`unittest.IsolatedAsyncioTestCase` for `async` tests).
3. Use mocks to isolate the code under test; for components that talk to the network or a browser, prefer a fake with the same async API over patching internals.
4. Test both success and failure cases.
5. Add the new test module to `TEST_CASES` in `run_tests.py` (end-to-end tests last).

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

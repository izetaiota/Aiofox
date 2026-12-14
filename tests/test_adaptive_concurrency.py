import time
import unittest
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

from aiofox import call_grace_instance
from aiofox.core.downloader import Downloader
from aiofox.crawler import Crawler
from aiofox.http import Request
from aiofox.http.response.text import TextResponse
from aiofox.middleware.adaptive_concurrency import AdaptiveConcurrencyMiddleware
from aiofox.settings import Settings
from aiofox.spider import Spider


class _Spider(Spider):
    name = 'test_spider'


class TestAdaptiveConcurrencyMiddleware(unittest.IsolatedAsyncioTestCase):
    """Test the AdaptiveConcurrencyMiddleware."""

    def setUp(self):
        self.crawler = MagicMock()
        self.crawler.settings = Settings({
            'ADAPTIVE_CONCURRENCY_ENABLED': True,
            'ADAPTIVE_CONCURRENCY_TARGET_RESPONSE_TIME': 0.5,
            'ADAPTIVE_CONCURRENCY_MIN_REQUESTS': 5,
            'ADAPTIVE_CONCURRENCY_MAX_REQUESTS': 20,
            'ADAPTIVE_CONCURRENCY_WINDOW_SIZE': 10,
            'ADAPTIVE_CONCURRENCY_ADJUSTMENT_INTERVAL': 1,
            'CONCURRENT_REQUESTS': 10,
        })
        # crawler settings are frozen in a real run: a settings.set() must never happen
        self.settings_set_patch = patch.object(
            self.crawler.settings, 'set', wraps=self.crawler.settings.set
        )
        self.mock_settings_set = self.settings_set_patch.start()

        self.spider = MagicMock()
        self.spider.name = 'test_spider'

        self.mock_logger = MagicMock()
        with patch.object(AdaptiveConcurrencyMiddleware, 'logger', self.mock_logger, create=True):
            self.middleware = AdaptiveConcurrencyMiddleware(self.crawler)
        self.middleware.logger = self.mock_logger
        self.middleware.logger.reset_mock()

        self.request = MagicMock()
        self.request.meta = {}
        self.response = MagicMock()

    def tearDown(self):
        self.settings_set_patch.stop()

    async def test_process_request_adds_start_time(self):
        """Test that process_request adds a start time to the request meta."""
        result = await self.middleware.process_request(self.request, self.spider)

        self.assertIsNone(result)
        self.assertIn('request_start_time', self.request.meta)
        self.assertIsInstance(self.request.meta['request_start_time'], float)

    async def test_process_response_calculates_time(self):
        """Test that process_response calculates the response time."""
        start_time = time.monotonic() - 0.3
        self.request.meta['request_start_time'] = start_time

        result = await self.middleware.process_response(self.request, self.response, self.spider)

        self.assertEqual(result, self.response)
        self.assertEqual(len(self.middleware.response_times), 1)
        self.assertAlmostEqual(self.middleware.response_times[0], 0.3, delta=0.1)

    async def test_adjust_concurrency_faster_responses(self):
        """Test that concurrency is increased when responses are faster than target."""
        self.middleware.response_times.extend([0.2] * self.middleware.window_size)
        self.middleware.current_concurrency = 10

        self.middleware._adjust_concurrency()

        self.assertGreater(self.middleware.current_concurrency, 10)
        # the new value reaches the live downloader, not the frozen settings
        self.crawler.engine.downloader.set_total_concurrency.assert_called_once_with(
            self.middleware.current_concurrency)
        self.mock_settings_set.assert_not_called()
        self.middleware.logger.info.assert_called_once()

    async def test_adjust_concurrency_slower_responses(self):
        """Test that concurrency is decreased when responses are slower than target."""
        self.middleware.response_times.extend([1.0] * self.middleware.window_size)
        self.middleware.current_concurrency = 10

        self.middleware._adjust_concurrency()

        self.assertLess(self.middleware.current_concurrency, 10)
        self.crawler.engine.downloader.set_total_concurrency.assert_called_once_with(
            self.middleware.current_concurrency)
        self.mock_settings_set.assert_not_called()
        self.middleware.logger.info.assert_called_once()

    async def test_adjust_concurrency_respects_min_max(self):
        """Test that concurrency adjustments respect the min and max limits."""
        self.middleware.response_times.extend([2.0] * self.middleware.window_size)
        self.middleware.current_concurrency = 6

        self.middleware._adjust_concurrency()
        self.assertEqual(self.middleware.current_concurrency, 5)

        self.middleware.response_times.clear()
        self.middleware.response_times.extend([0.1] * self.middleware.window_size)
        self.middleware.current_concurrency = 19

        self.middleware._adjust_concurrency()
        self.assertEqual(self.middleware.current_concurrency, 20)

    async def test_zero_response_time_does_not_crash(self):
        """A window of zero timings must not raise ZeroDivisionError."""
        self.middleware.response_times.extend([0.0] * self.middleware.window_size)
        self.middleware._adjust_concurrency()
        self.assertEqual(self.middleware.current_concurrency, 20)  # clamped to the maximum

    async def test_no_downloader_yet_is_tolerated(self):
        """The middleware is created before the engine: adjustments then go nowhere."""
        self.crawler.engine = SimpleNamespace(downloader=None)
        self.middleware.response_times.extend([0.2] * self.middleware.window_size)
        self.middleware._adjust_concurrency()
        self.assertGreater(self.middleware.current_concurrency, 10)

    async def test_disabled_middleware(self):
        """Test that the middleware does nothing when disabled."""
        self.middleware.enabled = False

        result = await self.middleware.process_request(self.request, self.spider)
        self.assertIsNone(result)
        self.assertNotIn('request_start_time', self.request.meta)

        result = await self.middleware.process_response(self.request, self.response, self.spider)
        self.assertEqual(result, self.response)
        self.assertEqual(len(self.middleware.response_times), 0)


class TestAdaptiveConcurrencyWithRealDownloader(unittest.IsolatedAsyncioTestCase):
    """Enabling the middleware used to abort the crawl: it called settings.set()
    on settings that the crawler had already frozen."""

    async def test_adjustment_reaches_a_real_downloader(self):
        settings = Settings({
            'ADAPTIVE_CONCURRENCY_ENABLED': True,
            'ADAPTIVE_CONCURRENCY_TARGET_RESPONSE_TIME': 0.5,
            'ADAPTIVE_CONCURRENCY_MIN_REQUESTS': 5,
            'ADAPTIVE_CONCURRENCY_MAX_REQUESTS': 64,
            'ADAPTIVE_CONCURRENCY_WINDOW_SIZE': 5,
            'ADAPTIVE_CONCURRENCY_ADJUSTMENT_INTERVAL': 0,
            'CONCURRENT_REQUESTS': 16,
            'CONCURRENT_REQUESTS_PER_DOMAIN': 8,
        })
        crawler = call_grace_instance(Crawler, _Spider, settings=settings)
        self.assertTrue(crawler.settings.frozen)

        # same wiring as the engine: the downloader holds the middlewares
        downloader = call_grace_instance(Downloader, crawler)
        crawler.engine = SimpleNamespace(downloader=downloader)
        middleware = [mw for mw in downloader.middleware.middlewares
                      if isinstance(mw, AdaptiveConcurrencyMiddleware)][0]
        self.assertTrue(middleware.enabled)

        request = Request('http://a.example/1')
        response = TextResponse(request.url, body=b'ok')
        for _ in range(5):
            await middleware.process_request(request, crawler.spider)
            request.meta['request_start_time'] = time.monotonic() - 0.1  # faster than the 0.5s target
            middleware.last_adjustment_time = time.monotonic() - 10
            await middleware.process_response(request, response, crawler.spider)

        # concurrency went up, both globally and on the per-domain slot
        self.assertGreater(downloader.total_concurrency, 16)
        self.assertEqual(downloader.total_concurrency, middleware.current_concurrency)
        await downloader.fetch(Request('http://a.example/2'))
        self.assertGreater(downloader.slots['a.example'].concurrency, 8)
        self.assertEqual(downloader.settings.getint('CONCURRENT_REQUESTS'), 16)


if __name__ == '__main__':
    unittest.main()

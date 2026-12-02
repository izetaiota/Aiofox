import time
import unittest
from unittest.mock import MagicMock, patch

from aiofox.middleware.adaptive_concurrency import AdaptiveConcurrencyMiddleware
from aiofox.settings import Settings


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
        self.mock_settings_set.reset_mock()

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
        start_time = time.time() - 0.3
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
        self.mock_settings_set.assert_called_with(
            'CONCURRENT_REQUESTS', self.middleware.current_concurrency
        )
        self.middleware.logger.info.assert_called_once()

    async def test_adjust_concurrency_slower_responses(self):
        """Test that concurrency is decreased when responses are slower than target."""
        self.middleware.response_times.extend([1.0] * self.middleware.window_size)
        self.middleware.current_concurrency = 10

        self.middleware._adjust_concurrency()

        self.assertLess(self.middleware.current_concurrency, 10)
        self.mock_settings_set.assert_called_with(
            'CONCURRENT_REQUESTS', self.middleware.current_concurrency
        )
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

    async def test_disabled_middleware(self):
        """Test that the middleware does nothing when disabled."""
        self.middleware.enabled = False

        result = await self.middleware.process_request(self.request, self.spider)
        self.assertIsNone(result)
        self.assertNotIn('request_start_time', self.request.meta)

        result = await self.middleware.process_response(self.request, self.response, self.spider)
        self.assertEqual(result, self.response)
        self.assertEqual(len(self.middleware.response_times), 0)


if __name__ == '__main__':
    unittest.main()

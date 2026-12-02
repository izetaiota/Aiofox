import asyncio
import unittest
from unittest.mock import AsyncMock, MagicMock, patch

from aiofox.core.engine import ExecutionEngine
from aiofox.settings import Settings


class TestEngineMemoryManagement(unittest.IsolatedAsyncioTestCase):
    """Test the memory management optimizations in the ExecutionEngine."""

    def setUp(self):
        self.crawler = MagicMock()
        self.crawler.settings = Settings({
            'GC_ENABLED': True,
            'GC_FREQUENCY': 3,
        })

        self.spider = MagicMock()
        self.spider.name = 'test_spider'

        self.slot = MagicMock()
        self.slot.close_if_idle = True
        self.slot.inprogress = set()

        with patch('aiofox.core.engine.call_grace_instance') as mock_call, \
                patch.object(ExecutionEngine, 'di', MagicMock(), create=True):
            mock_downloader = MagicMock()
            mock_downloader.slot.transferring = set()
            mock_downloader.slot.queue = []
            mock_downloader.active = set()
            mock_scraper = MagicMock()
            mock_scraper.slot.active = set()
            mock_scraper.slot.queue = []
            mock_scraper.slot.active_size = 0
            mock_call.side_effect = lambda name, *a, **kw: (
                mock_downloader if name == 'downloader' else mock_scraper
            )
            self.engine = ExecutionEngine(self.crawler, lambda: None)

        self.engine.logger = MagicMock()
        self.engine.slot = self.slot
        self.engine.spider_is_idle = AsyncMock(return_value=False)

        self._real_sleep = asyncio.sleep

        async def _yield_sleep(*args, **kwargs):
            await self._real_sleep(0)

        self.sleep_patch = patch(
            'aiofox.core.engine.asyncio.sleep',
            new=AsyncMock(side_effect=_yield_sleep),
        )
        self.mock_sleep = self.sleep_patch.start()

        self.gc_patch = patch('gc.collect')
        self.mock_gc = self.gc_patch.start()

    def tearDown(self):
        self.sleep_patch.stop()
        self.gc_patch.stop()

    async def _run_heart_beat(self, iterations):
        task = asyncio.create_task(self.engine.heart_beat(0.1, self.spider, self.slot))
        for _ in range(iterations):
            await self._real_sleep(0)
        task.cancel()
        try:
            await task
        except asyncio.CancelledError:
            pass

    async def test_gc_enabled(self):
        """Test that garbage collection runs when enabled."""
        await self._run_heart_beat(10)
        self.assertGreaterEqual(self.mock_gc.call_count, 2)
        self.assertLessEqual(self.mock_gc.call_count, 4)

    async def test_gc_disabled(self):
        """Test that garbage collection doesn't run when disabled."""
        self.crawler.settings.set('GC_ENABLED', False)
        await self._run_heart_beat(10)
        self.mock_gc.assert_not_called()

    async def test_gc_frequency(self):
        """Test that garbage collection respects the frequency setting."""
        self.crawler.settings.set('GC_FREQUENCY', 5)
        await self._run_heart_beat(15)
        self.assertGreaterEqual(self.mock_gc.call_count, 2)
        self.assertLessEqual(self.mock_gc.call_count, 4)

    async def test_gc_exception_handling(self):
        """Test that exceptions in garbage collection are handled properly."""
        self.mock_gc.side_effect = Exception("Test exception")
        await self._run_heart_beat(6)
        self.engine.logger.warning.assert_called()
        self.assertGreater(self.mock_sleep.call_count, 3)


if __name__ == '__main__':
    unittest.main()

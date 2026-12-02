import asyncio
import unittest
from unittest.mock import AsyncMock, MagicMock, patch

from aiofox.core.engine import ExecutionEngine
from aiofox.settings import Settings


class TestEngineTaskBeat(unittest.IsolatedAsyncioTestCase):
    """Test the task beat optimizations in the ExecutionEngine."""

    def setUp(self):
        self.crawler = MagicMock()
        self.crawler.settings = Settings({
            'TASK_BEAT_ACTIVE_SLEEP': 0.1,
            'TASK_BEAT_IDLE_SLEEP': 0.5,
            'TASK_BEAT_BATCH_SIZE': 10,
        })

        self.slot = MagicMock()
        self.slot.scheduler = MagicMock()
        self.slot.scheduler.async_next_request = AsyncMock()
        self.slot.add_request = MagicMock()

        with patch('aiofox.core.engine.call_grace_instance', return_value=MagicMock()), \
                patch.object(ExecutionEngine, 'di', MagicMock(), create=True):
            self.engine = ExecutionEngine(self.crawler, lambda: None)

        self.engine.logger = MagicMock()
        self.engine._needs_backout = MagicMock(return_value=False)
        self.engine.slot = self.slot
        self.engine.downloader = MagicMock()
        self.engine.downloader.fetch = AsyncMock()

        self._real_sleep = asyncio.sleep

        async def _yield_sleep(*args, **kwargs):
            await self._real_sleep(0)

        self.sleep_patch = patch(
            'aiofox.core.engine.asyncio.sleep',
            new=AsyncMock(side_effect=_yield_sleep),
        )
        self.mock_sleep = self.sleep_patch.start()

    def tearDown(self):
        self.sleep_patch.stop()

    async def _run_task_beat(self, iterations):
        task = asyncio.create_task(self.engine.task_beat())
        for _ in range(iterations):
            await self._real_sleep(0)
        task.cancel()
        try:
            await task
        except asyncio.CancelledError:
            pass

    async def test_task_beat_with_requests(self):
        """Test that task_beat processes requests when available."""
        mock_requests = [MagicMock() for _ in range(3)]
        self.slot.scheduler.async_next_request.side_effect = [mock_requests, []]

        await self._run_task_beat(2)

        self.slot.scheduler.async_next_request.assert_any_call(count=10)
        self.assertEqual(self.slot.add_request.call_count, 3)
        self.assertEqual(self.engine.downloader.fetch.call_count, 3)
        self.mock_sleep.assert_any_call(0.1)

    async def test_task_beat_no_requests(self):
        """Test that task_beat handles the case when no requests are available."""
        self.slot.scheduler.async_next_request.return_value = []

        await self._run_task_beat(2)

        self.slot.scheduler.async_next_request.assert_called()
        self.slot.add_request.assert_not_called()
        self.engine.downloader.fetch.assert_not_called()
        self.mock_sleep.assert_called_with(0.5)

    async def test_task_beat_with_backout(self):
        """Test that task_beat respects the backout condition."""
        self.engine._needs_backout.return_value = True

        await self._run_task_beat(2)

        self.slot.scheduler.async_next_request.assert_not_called()
        self.mock_sleep.assert_called_with(0.5)


if __name__ == '__main__':
    unittest.main()

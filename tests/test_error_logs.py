"""Failures the engine recovers from are logged with their traceback: a line
without one says what went wrong, but not where."""
import asyncio
import contextlib
import unittest
from collections import deque
from types import SimpleNamespace
from unittest.mock import AsyncMock

from aiofox.crawler import CrawlerProcess
from aiofox.http import Request
from aiofox.settings import Settings
from aiofox.utils.log import LogFormatter, logger

from test_engine_request_tracking import make_engine


def setUpModule():
    # the engine logs at import time with the default DEBUG level; keep test output readable
    LogFormatter.get_logger(logger, settings=Settings({'LOG_LEVEL': 'CRITICAL'}))


class _ErrorsLogged:
    """Collects, as text, what the logger writes at ERROR or above."""

    def __enter__(self):
        self.messages = []
        self.sink = logger.add(self.messages.append, level='ERROR')
        return self

    def __exit__(self, *exc_info):
        logger.remove(self.sink)

    def text(self):
        return ''.join(self.messages)


class TestErrorLogs(unittest.IsolatedAsyncioTestCase):

    async def test_start_requests_that_fail_are_logged_with_their_traceback(self):
        engine = make_engine()
        engine.running = True
        engine.logger = logger
        engine.downloader.needs_backout = lambda: False
        engine.scraper.slot = SimpleNamespace(needs_backout=lambda: False)

        async def broken_start_requests():
            raise RuntimeError('boom in start_requests')
            yield  # noqa: unreachable, makes this an async generator

        engine.slot.start_requests = broken_start_requests()
        with _ErrorsLogged() as logged:
            await engine.start_spider_request(engine.spider)
        # the crawl goes on without the start requests
        self.assertIsNone(engine.slot.start_requests)
        engine.crawl.assert_not_awaited()
        self.assertIn('Error while obtaining start requests', logged.text())
        self.assertIn('RuntimeError: boom in start_requests', logged.text())

    async def test_a_request_the_scheduler_cannot_release_is_logged_with_its_traceback(self):
        release = AsyncMock(side_effect=RuntimeError('queue is gone'))
        engine = make_engine(release=release)
        engine.logger = logger
        request = Request('http://example.com/')
        engine.slot.add_request(request)

        with _ErrorsLogged() as logged:
            await engine.request_finished(request)

        # done as far as the engine is concerned, and the failure was not raised
        self.assertNotIn(request, engine.slot.inprogress)
        self.assertIn('Could not release request <GET http://example.com/> in the scheduler', logged.text())
        self.assertIn('RuntimeError: queue is gone', logged.text())

    async def test_a_crawl_state_that_cannot_be_saved_is_logged_with_its_traceback(self):
        async def persist(slot):
            raise OSError('disk full')

        heartbeat = AsyncMock(side_effect=RuntimeError('no heartbeat'))
        engine = make_engine()
        engine.running = False  # nothing to check for idleness
        engine.logger = logger
        engine.settings = Settings({'GC_ENABLED': False})
        engine.call_helper = lambda function, *args: function(*args)
        engine.slot.scheduler = SimpleNamespace(persist=persist, heartbeat=heartbeat)
        engine.downloader = SimpleNamespace(needs_backout=lambda: False, active=set(),
                                            transferring_count=lambda: 0, queue_count=lambda: 0)
        engine.scraper = SimpleNamespace(slot=SimpleNamespace(active=set(), queue=deque(), active_size=0))

        beat = asyncio.create_task(engine.heart_beat(0.01, engine.spider, engine.slot))
        try:
            with _ErrorsLogged() as logged:
                await asyncio.sleep(0.1)
        finally:
            beat.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await beat

        # the heartbeat goes on after both failures
        self.assertGreater(heartbeat.call_count, 1)
        self.assertIn('Could not save the crawl state', logged.text())
        self.assertIn('OSError: disk full', logged.text())
        self.assertIn('Scheduler heartbeat failed', logged.text())
        self.assertIn('RuntimeError: no heartbeat', logged.text())

    async def test_a_spider_that_cannot_be_closed_at_shutdown_is_logged_with_its_traceback(self):
        engine = SimpleNamespace(spider=SimpleNamespace(name='stuck'), logger=logger,
                                 close_spider=AsyncMock(side_effect=RuntimeError('stuck')))

        with _ErrorsLogged() as logged:
            await CrawlerProcess._close_spider(engine)

        self.assertIn('Could not close spider stuck during shutdown', logged.text())
        self.assertIn('RuntimeError: stuck', logged.text())


if __name__ == '__main__':
    unittest.main()

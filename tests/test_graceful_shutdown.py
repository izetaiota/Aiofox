"""Shutdown on SIGINT / SIGTERM: open spiders close the normal way first.

Their in-flight requests go back to the scheduler and a persistent crawl
state is written, instead of the tasks being cancelled and the work lost.
"""
import asyncio
import os
import pickle
import signal
import tempfile
import threading
import time
import unittest
from functools import partial
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

from aiofox import call_grace_instance, signals
from aiofox.crawler import CrawlerProcess
from aiofox.http import Request
from aiofox.libs.job import JobDir
from aiofox.settings import Settings
from aiofox.spider import Spider
from aiofox.utils.log import LogFormatter, logger

from test_crawl_e2e import _CrawlCase


def setUpModule():
    LogFormatter.get_logger(logger, settings=Settings({'LOG_LEVEL': 'CRITICAL'}))


def make_process(engines, timeout=5.0):
    """A CrawlerProcess built without ``__init__``, which installs signal handlers."""
    process = CrawlerProcess.__new__(CrawlerProcess)
    process.settings = Settings({'SHUTDOWN_TIMEOUT': timeout})
    process._crawlers = {MagicMock(engine=engine) for engine in engines}
    return process


def make_engine(close_spider=None):
    return SimpleNamespace(
        spider=SimpleNamespace(name='slow'),
        close_spider=AsyncMock() if close_spider is None else close_spider,
        logger=MagicMock())


class TestCloseOpenSpiders(unittest.IsolatedAsyncioTestCase):

    async def test_every_open_spider_is_closed_with_reason_shutdown(self):
        first, second = make_engine(), make_engine()
        # a crawler whose engine is not started yet has nothing to close
        await make_process([first, None, second])._close_open_spiders()
        first.close_spider.assert_awaited_once_with(first.spider, reason='shutdown')
        second.close_spider.assert_awaited_once_with(second.spider, reason='shutdown')

    async def test_a_failing_close_is_logged_and_does_not_stop_the_others(self):
        async def failing(spider, reason=None):
            raise RuntimeError('boom')

        broken, healthy = make_engine(failing), make_engine()
        await make_process([broken, healthy])._close_open_spiders()
        healthy.close_spider.assert_awaited_once_with(healthy.spider, reason='shutdown')
        broken.logger.exception.assert_called_once()

    async def test_a_spider_that_does_not_close_in_time_does_not_block_the_shutdown(self):
        never = asyncio.Event()

        async def hanging(spider, reason=None):
            await never.wait()

        engine = make_engine(hanging)
        started = time.monotonic()
        await make_process([engine], timeout=0.2)._close_open_spiders()
        self.assertGreaterEqual(time.monotonic() - started, 0.2)
        self.assertLess(time.monotonic() - started, 2)
        # the closer is still waiting: the task cancellation that follows the timeout stops it
        for task in asyncio.all_tasks():
            if task is not asyncio.current_task():
                task.cancel()

    async def test_the_shutdown_cancels_the_batches_of_a_run_in_progress(self):
        # run() waits on one gather() per batch of crawlers and keeps them, so that
        # the shutdown can cancel a batch that is still running
        async def crawl(seconds):
            await asyncio.sleep(seconds)

        class FakeCrawler:  # a plain object: CrawlerProcess keeps its crawlers in a set
            def __init__(self, seconds):
                self.crawl = partial(crawl, seconds)

        process = CrawlerProcess.__new__(CrawlerProcess)
        process.settings = Settings({'SHUTDOWN_TIMEOUT': 0.2})
        process._crawlers = set()
        process._active = set()
        process._group = []
        process.bootstrap_failed = False
        process.active_crawler(FakeCrawler(0.01))
        running = asyncio.create_task(process.run())
        await asyncio.sleep(0.005)
        process.active_crawler(FakeCrawler(5))
        await asyncio.sleep(0.1)  # the first batch is done and kept, the second one is running
        self.assertTrue(process._group)

        # the shutdown cancels every task of the loop, this test's own included
        this_test = asyncio.current_task()
        all_tasks = asyncio.all_tasks

        def tasks_of_the_process():
            return {task for task in all_tasks() if task is not this_test}

        with patch.object(asyncio, 'all_tasks', tasks_of_the_process):
            stopping = asyncio.create_task(process._graceful_stop_reactor())
            await asyncio.sleep(0.1)
        # it got past the batches (a list of results has no .cancel()): it is waiting now
        if stopping.done() and not stopping.cancelled():
            self.fail(f'the shutdown ended with {stopping.exception()!r}')
        self.assertTrue(running.done())


# -- end to end --------------------------------------------------------------


class SlowSpider(Spider):
    """One request answered after 3 seconds and a fast one."""

    name = 'graceful_shutdown'
    custom_settings = {'SPIDER_IDLE': False}
    loop = None
    visited = None

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.visited = []

    async def start_requests(self):
        self.loop = asyncio.get_running_loop()  # lets the test talk to the crawl's loop
        yield Request(f'{self.start_urls[0]}/slow?secs=3')
        yield Request(f'{self.start_urls[0]}/ok', callback=self.parse)

    async def parse(self, response):
        self.visited.append(response.url)
        yield


class TestGracefulShutdownEndToEnd(_CrawlCase):
    """The crawl runs in its own thread and event loop, like a real process."""

    async def test_shutdown_saves_the_inflight_request_and_closes_the_spider(self):
        jobdir = os.path.join(tempfile.mkdtemp(), 'job')
        # the signal handler re-arms itself with signal.signal(), which Python only
        # allows in the main thread; here the "signal" arrives in the crawl's thread
        with patch('aiofox.crawler.install_shutdown_handlers'):
            process = call_grace_instance("crawler_process", Settings({
                'LOG_LEVEL': 'CRITICAL', 'JOBDIR': jobdir, 'SPIDER_IDLE': False,
                'CONCURRENT_REQUESTS': 4, 'RETRY_ENABLED': False}))
            crawler = process.create_crawler(SlowSpider, start_urls=[self.base])
            reasons = []

            def on_spider_closed(spider, reason):
                reasons.append(reason)

            # a named function: the dispatcher only keeps a weak reference to its receivers
            crawler.signals.connect(on_spider_closed, signals.spider_closed)
            process.crawl(crawler)

            thread = threading.Thread(target=process.start, daemon=True)
            started = time.monotonic()
            thread.start()
            while not self.hits('/slow?secs=3'):
                self.assertLess(time.monotonic() - started, 10, 'the crawl did not start')
                await asyncio.sleep(0.02)
            # the fast request is done and the slow one (3 seconds) still in flight; on a busy
            # machine the fast one takes longer than any fixed wait, so it is waited for
            while not crawler.spider.visited:
                self.assertLess(time.monotonic() - started, 2.5, 'the fast request was not crawled in time')
                await asyncio.sleep(0.02)
            crawler.spider.loop.call_soon_threadsafe(
                process._signal_shutdown, signal.SIGTERM, None)
            while thread.is_alive():
                self.assertLess(time.monotonic() - started, 20, 'the process did not shut down')
                await asyncio.sleep(0.05)

        # the slow request was neither crawled nor lost: it was saved for the next run
        state = JobDir(jobdir).load()
        saved = sorted(pickle.loads(item)['url'] for item in state['requests'])
        self.assertEqual(saved, [f'{self.base}/slow?secs=3'])
        self.assertEqual(crawler.spider.visited, [f'{self.base}/ok'])
        self.assertEqual(reasons, ['shutdown'])
        self.assertEqual(crawler.stats.get_value('finish_reason'), 'shutdown')
        # it did not wait for the slow response (3 seconds) to shut down
        self.assertLess(time.monotonic() - started, 2.9)


if __name__ == '__main__':
    unittest.main()

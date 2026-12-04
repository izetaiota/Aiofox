"""The engine keeps a request "in progress" until its result is processed.

That is what lets a persistent scheduler give unfinished requests back when
the spider closes: a request popped from the queue is released only after the
scraper is done with its response (or its download failure).
"""
import asyncio
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

from aiofox import call_grace_instance
from aiofox.core.engine import ExecutionEngine
from aiofox.core.engine import Slot as EngineSlot
from aiofox.crawler import Crawler
from aiofox.http import Request, TextResponse
from aiofox.settings import Settings
from aiofox.spider import Spider
from aiofox.utils.log import LogFormatter, logger


def setUpModule():
    LogFormatter.get_logger(logger, settings=Settings({'LOG_LEVEL': 'CRITICAL'}))


def make_engine(release=None):
    """An ExecutionEngine with its collaborators replaced by fakes."""
    engine = ExecutionEngine.__new__(ExecutionEngine)
    engine.di = {'request': Request, 'response': TextResponse}
    engine.logger = MagicMock()
    engine.spider = SimpleNamespace(name='tracking')
    engine.logformatter = MagicMock()
    engine.logformatter.crawled.return_value = None
    engine.signals = SimpleNamespace(send_catch_log=AsyncMock(),
                                     send_catch_log_coroutine=AsyncMock())
    scheduler = SimpleNamespace(release=AsyncMock() if release is None else release)
    engine.slot = EngineSlot(None, True, scheduler, None)
    engine.scraper = SimpleNamespace(enqueue_scrape=AsyncMock())
    engine.crawl = AsyncMock()
    engine.downloader = SimpleNamespace(fetch=AsyncMock())
    engine._pending_downloads = {}
    return engine


class TestDownloaderOutputTracking(unittest.IsolatedAsyncioTestCase):

    async def test_the_outcome_of_a_direct_download_goes_to_its_caller(self):
        engine = make_engine()
        request = Request('http://example.com/1')
        response = TextResponse('http://example.com/1', body=b'<html></html>')
        future = asyncio.get_running_loop().create_future()
        engine._pending_downloads[request] = future

        await engine._handle_downloader_output(response, request, engine.spider)

        self.assertIs(await future, response)
        self.assertIs(response.request, request)
        self.assertEqual(engine._pending_downloads, {})
        # it is nobody's response to scrape, and no request the scheduler knows about
        engine.scraper.enqueue_scrape.assert_not_awaited()
        engine.slot.scheduler.release.assert_not_awaited()

    async def test_a_direct_download_follows_the_request_a_middleware_returns(self):
        engine = make_engine()
        original, replacement = Request('http://example.com/1'), Request('http://example.com/2')
        future = asyncio.get_running_loop().create_future()
        engine._pending_downloads[original] = future

        await engine._handle_downloader_output(replacement, replacement, engine.spider, original)

        engine.downloader.fetch.assert_awaited_once_with(replacement)
        self.assertIs(engine._pending_downloads.get(replacement), future)
        self.assertFalse(future.done())
        engine.crawl.assert_not_awaited()  # the replacement skips the scheduler too

    async def test_a_failed_download_is_raised_to_the_caller(self):
        engine = make_engine()
        request = Request('http://example.com/1')
        failure = TimeoutError('too slow')
        future = asyncio.get_running_loop().create_future()
        engine._pending_downloads[request] = future

        await engine._handle_downloader_output(failure, request, engine.spider)

        self.assertIs(future.result(), failure)
        engine.scraper.enqueue_scrape.assert_not_awaited()

    async def test_a_caller_that_gave_up_gets_nothing(self):
        engine = make_engine()
        request = Request('http://example.com/1')
        future = asyncio.get_running_loop().create_future()
        engine._pending_downloads[request] = future
        future.cancel()

        # late outcome: dropped, and never handed to the spider's callbacks
        await engine._handle_downloader_output(TextResponse(request.url), request, engine.spider)
        await engine._handle_downloader_output(Request('http://example.com/2'), request, engine.spider,
                                              request)
        self.assertTrue(future.cancelled())
        engine.downloader.fetch.assert_not_awaited()
        engine.scraper.enqueue_scrape.assert_not_awaited()
    async def test_a_replaced_request_finishes_the_original(self):
        engine = make_engine()
        spider = SimpleNamespace()
        original, replacement = Request('http://example.com/1'), Request('http://example.com/2')
        engine.slot.add_request(original)

        # a process_request middleware swapped the request for another one
        await engine._handle_downloader_output(replacement, replacement, spider, original)

        engine.crawl.assert_awaited_once_with(replacement, spider)
        # without this the original would stay in progress forever: the spider would never be idle
        self.assertEqual(engine.slot.inprogress, set())
        engine.slot.scheduler.release.assert_awaited_once_with(original)
        engine.scraper.enqueue_scrape.assert_not_awaited()

    async def test_a_response_stays_in_progress_until_the_scraper_is_done(self):
        engine = make_engine()
        spider = SimpleNamespace()
        original = Request('http://example.com/1')
        response = TextResponse('http://example.com/1', body=b'<html></html>')
        engine.slot.add_request(original)

        await engine._handle_downloader_output(response, original, spider, original)

        engine.scraper.enqueue_scrape.assert_awaited_once_with(response, original, spider, original)
        self.assertIs(response.request, original)
        self.assertEqual(engine.slot.inprogress, {original})
        engine.slot.scheduler.release.assert_not_awaited()

    async def test_without_an_original_the_request_itself_is_tracked(self):
        engine = make_engine()
        request = Request('http://example.com/1')
        failure = TimeoutError('too slow')
        await engine._handle_downloader_output(failure, request, engine.spider)
        engine.scraper.enqueue_scrape.assert_awaited_once_with(failure, request, engine.spider, request)

    async def test_request_finished_releases_and_stops_tracking(self):
        engine = make_engine()
        request = Request('http://example.com/1')
        engine.slot.add_request(request)
        await engine.request_finished(request)
        self.assertEqual(engine.slot.inprogress, set())
        engine.slot.scheduler.release.assert_awaited_once_with(request)

    async def test_a_failing_release_is_logged_not_raised(self):
        engine = make_engine(release=AsyncMock(side_effect=ConnectionError('redis is down')))
        request = Request('http://example.com/1')
        engine.slot.add_request(request)
        await engine.request_finished(request)  # the request is done whatever the queue thinks
        self.assertEqual(engine.slot.inprogress, set())
        engine.logger.exception.assert_called_once()  # with the traceback


# -- scraper -----------------------------------------------------------------


class _Spider(Spider):
    name = 'tracking'
    gate = None
    visited = None

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.visited = []
        self.gate = asyncio.Event()

    async def parse(self, response):
        self.visited.append(response.url)
        yield

    async def blocked(self, response):
        await self.gate.wait()
        yield

    async def failing(self, response):
        raise ValueError('bad parser')


class TestScraper(unittest.IsolatedAsyncioTestCase):

    async def asyncSetUp(self):
        self.crawler = call_grace_instance(Crawler, _Spider, settings=Settings({'LOG_LEVEL': 'CRITICAL'}))
        # what Crawler.crawl() does before it builds the engine: loads the log formatter, etc.
        await self.crawler.DI.inject_runner()
        self.crawler.engine = SimpleNamespace(request_finished=AsyncMock())
        self.spider = self.crawler.spider
        self.scraper = call_grace_instance('scraper', self.crawler)

    async def asyncTearDown(self):
        self.spider.gate.set()
        if self.scraper.slot is not None:  # closing a spider that was never opened is not supported
            await self.scraper.close_spider(self.spider)

    @staticmethod
    def response(url, body=b'<html></html>'):
        return TextResponse(url, body=body)

    async def test_a_result_is_scraped_as_soon_as_it_arrives(self):
        await self.scraper.open_spider(self.spider)
        request = Request('http://example.com/1', callback=self.spider.parse)

        await self.scraper.enqueue_scrape(self.response(request.url), request, self.spider, request)
        # the scraper used to poll its queue every 2 seconds; now it is woken up
        await asyncio.sleep(0.05)

        self.assertEqual(self.spider.visited, [request.url])
        self.crawler.engine.request_finished.assert_awaited_once_with(request)
        self.assertFalse(self.scraper.slot.queue or self.scraper.slot.active)

    async def test_the_engine_releases_the_original_request(self):
        await self.scraper.open_spider(self.spider)
        original = Request('http://example.com/1', callback=self.spider.parse)
        replaced = Request('http://example.com/2', callback=self.spider.parse)
        response = self.response(replaced.url)

        await self.scraper.enqueue_scrape(response, replaced, self.spider, original)
        await asyncio.sleep(0.05)

        self.assertEqual(self.spider.visited, [replaced.url])
        self.crawler.engine.request_finished.assert_awaited_once_with(original)

    async def test_a_failing_callback_still_finishes_the_request(self):
        await self.scraper.open_spider(self.spider)
        request = Request('http://example.com/1', callback=self.spider.failing)

        await self.scraper.enqueue_scrape(self.response(request.url), request, self.spider, request)
        await asyncio.sleep(0.05)

        self.assertEqual(self.spider.visited, [])
        self.crawler.engine.request_finished.assert_awaited_once_with(request)
        self.assertFalse(self.scraper.slot.queue or self.scraper.slot.active)

    async def test_pending_requests_lists_what_is_not_processed_yet(self):
        await self.scraper.open_spider(self.spider)
        # stop the pump: what is queued now stays queued
        self.scraper.task_scrape_next.cancel()
        await asyncio.sleep(0)
        waiting = Request('http://example.com/1', callback=self.spider.parse)
        original = Request('http://example.com/2', callback=self.spider.parse)
        replaced = Request('http://example.com/3', callback=self.spider.parse)

        await self.scraper.enqueue_scrape(self.response(waiting.url), waiting, self.spider, waiting)
        await self.scraper.enqueue_scrape(self.response(replaced.url), replaced, self.spider, original)
        # the originals are what the engine tracks
        self.assertEqual(self.scraper.pending_requests(), [waiting, original])

    async def test_pending_requests_while_no_spider_is_open(self):
        self.assertEqual(self.scraper.pending_requests(), [])


if __name__ == '__main__':
    unittest.main()

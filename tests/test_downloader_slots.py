"""Unit tests for the downloader's per-domain slots, browser slot isolation
and request routing. They drive a real Downloader with stub middleware and
handlers, so no network or browser is involved."""
import asyncio
import sys
import time
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

from aiofox import call_grace_instance
from aiofox.core.downloader import Downloader
from aiofox.core.downloader.handlers.aiohttp import AioHttpDownloadHandler
from aiofox.core.downloader.handlers.playwright import PlaywrightDownloadHandler
from aiofox.crawler import Crawler
from aiofox.exceptions import NotConfigured
from aiofox.http import Request
from aiofox.http.response.text import TextResponse
from aiofox.settings import Settings
from aiofox.spider import Spider
from aiofox.utils.log import LogFormatter, logger


def setUpModule():
    # the engine logs at import time with the default DEBUG level; keep test output readable
    LogFormatter.get_logger(logger, settings=Settings({'LOG_LEVEL': 'CRITICAL'}))


class _NoMiddleware:
    """Downloader middleware manager stand-in that returns its input unchanged."""

    def __init__(self):
        self.process_response_result = None

    async def process_request(self, spider, request):
        return None

    async def process_response(self, spider, request, response):
        return self.process_response_result if self.process_response_result is not None else response

    async def process_exception(self, spider, request, exception):
        return exception


class _GatedHandler:
    """Download handler that holds every request until its gate is opened."""

    def __init__(self):
        self.calls = []
        self.gate = asyncio.Event()
        self.inflight = 0
        self.max_inflight = 0

    async def download_request(self, request, spider):
        self.calls.append(request)
        self.inflight += 1
        self.max_inflight = max(self.max_inflight, self.inflight)
        try:
            await self.gate.wait()
        finally:
            self.inflight -= 1
        return TextResponse(request.url, status=200, body=b'ok')


class _SlotsSpider(Spider):
    name = 'slots'


async def _settle(downloader, ticks=3):
    """Let the queue pump run *ticks* times."""
    for _ in range(ticks):
        await asyncio.sleep(Downloader.QUEUE_POLL_INTERVAL + 0.02)


def make_downloader(**settings):
    crawler = call_grace_instance(Crawler, _SlotsSpider, settings=Settings(settings))
    downloader = call_grace_instance(Downloader, crawler)
    downloader.middleware = _NoMiddleware()
    downloader.handlers = _GatedHandler()
    downloader.engine = SimpleNamespace(_handle_downloader_output=AsyncMock())
    return downloader


class TestDownloaderSlots(unittest.IsolatedAsyncioTestCase):

    async def asyncSetUp(self):
        self.downloader = make_downloader(CONCURRENT_REQUESTS_PER_DOMAIN=1, CONCURRENT_REQUESTS=16)
        self.spider = self.downloader.crawler.spider
        await self.downloader.open(self.spider, self.downloader.engine)

    async def asyncTearDown(self):
        gate = getattr(self.downloader.handlers, 'gate', None)
        if gate is not None:
            gate.set()
        await self.downloader.close()

    def request(self, host, path='/', **meta):
        return Request(f'http://{host}{path}', meta=meta or None)

    async def test_requests_are_split_per_domain(self):
        dl = self.downloader
        await dl.fetch(self.request('a.example', '/1'))
        await dl.fetch(self.request('a.example', '/2'))
        await dl.fetch(self.request('b.example', '/1'))
        await _settle(dl)

        # one slot per domain, each limited to CONCURRENT_REQUESTS_PER_DOMAIN = 1
        self.assertEqual(set(dl.slots), {'a.example', 'b.example'})
        self.assertEqual(len(dl.slots['a.example'].queue), 1)
        self.assertEqual(dl.transferring_count(), 2)
        self.assertEqual(dl.handlers.max_inflight, 2)

    async def test_browser_requests_use_their_own_slot_and_page_cap(self):
        dl = self.downloader
        dl.browser_max_pages = 1
        dl.browser_handler = _GatedHandler()
        http = self.request('a.example', '/http')
        browser = [self.request('a.example', f'/pw{i}', playwright=True) for i in range(2)]

        await dl.fetch(http)
        for request in browser:
            await dl.fetch(request)
        await _settle(dl)

        # HTTP keeps the plain slot, browser requests get a namespaced one
        self.assertEqual(set(dl.slots), {'a.example', 'playwright:a.example'})
        # the global page cap (1) holds the second browser request while HTTP
        # for the same domain is already in flight
        self.assertEqual(len(dl.handlers.calls), 1)
        self.assertEqual(len(dl.browser_handler.calls), 1)
        self.assertEqual(len(dl.slots['playwright:a.example'].queue), 1)

        dl.handlers.gate.set()
        dl.browser_handler.gate.set()
        await _settle(dl, ticks=6)
        self.assertEqual(len(dl.browser_handler.calls), 2)
        outputs = [call.args[0] for call in dl.engine._handle_downloader_output.call_args_list]
        self.assertEqual([response.url for response in outputs],
                         [http.url, browser[0].url, browser[1].url])

    async def test_download_slot_meta_groups_different_domains(self):
        dl = self.downloader
        for host in ('a.example', 'b.example'):
            await dl.fetch(self.request(host, download_slot='shared'))
        await _settle(dl)
        # both requests map to the slot named by the caller, so only one runs at a time
        self.assertEqual(set(dl.slots), {'shared'})
        self.assertEqual(len(dl.handlers.calls), 1)

    async def test_delay_paces_a_slot(self):
        dl = self.downloader
        # slots read the downloader's delay settings when they are created
        dl.delay = 0.5
        dl.randomize_delay = False
        await dl.fetch(self.request('slow.example', '/1'))
        await dl.fetch(self.request('slow.example', '/2'))
        await _settle(dl)
        # the second request waits for the slot's delay instead of starting with the first
        self.assertEqual(len(dl.handlers.calls), 1)
        self.assertGreater(dl.slots['slow.example'].next_start_time, 0)

    async def test_idle_slots_are_removed(self):
        dl = self.downloader
        await dl.fetch(self.request('a.example'))
        await _settle(dl)
        self.assertIn('a.example', dl.slots)
        dl.handlers.gate.set()
        await _settle(dl, ticks=6)
        self.assertEqual(dl.slots, {})

    async def test_a_slot_made_anew_keeps_the_delay_of_its_key(self):
        dl = self.downloader
        await dl.fetch(self.request('a.example'))
        await _settle(dl)
        slot = dl.slots['a.example']
        # the delay of a slot can change while the crawl runs (the AutoThrottle middleware does it)
        slot.delay = 0.5
        dl.handlers.gate.set()
        await _settle(dl, ticks=6)
        # the idle slot is gone; what its delay was stays with its key
        self.assertEqual(dl.slots, {})
        self.assertEqual(dl.slot_delays, {'a.example': 0.5})
        # the slot made for the key's next request continues with that delay
        await dl.fetch(self.request('a.example', '/2'))
        self.assertIsNot(dl.slots['a.example'], slot)
        self.assertEqual(dl.slots['a.example'].delay, 0.5)
        # a key that never had a slot still starts from DOWNLOAD_DELAY
        await dl.fetch(self.request('b.example'))
        self.assertEqual(dl.slots['b.example'].delay, dl.delay)

    async def test_spider_hook_is_skipped_when_middleware_returns_a_request(self):
        dl = self.downloader
        retry = self.request('a.example', '/retry', dont_filter=True)
        dl.middleware.process_response_result = retry
        hook = MagicMock()
        self.spider.process_response = hook
        dl.handlers.gate.set()
        await dl.fetch(self.request('a.example', '/first'))
        await _settle(dl, ticks=6)
        # the retry request goes straight back to the engine; the spider hook never
        # sees a Request where it expects a response
        hook.assert_not_called()
        outputs = [call.args[0] for call in dl.engine._handle_downloader_output.call_args_list]
        self.assertEqual(outputs, [retry])

    async def test_spider_exception_hook_is_skipped_when_middleware_returns_a_request(self):
        dl = self.downloader
        retry = self.request('a.example', '/retry', dont_filter=True)

        class _RetryOnException:
            async def process_request(self, spider, request):
                raise ConnectionResetError('boom')

            async def process_response(self, spider, request, response):
                return response

            async def process_exception(self, spider, request, exception):
                return retry

        dl.middleware = _RetryOnException()
        # a spider hook like the old templates' `raise exc` must not run after a
        # middleware already turned the failure into a retry
        hook = MagicMock()
        self.spider.process_exception = hook
        await dl.fetch(self.request('a.example', '/first'))
        await _settle(dl, ticks=6)
        hook.assert_not_called()
        outputs = [call.args[0] for call in dl.engine._handle_downloader_output.call_args_list]
        self.assertEqual(outputs, [retry])

    async def test_spider_exception_hook_runs_when_nothing_handled_the_failure(self):
        dl = self.downloader

        class _FailingHandler:
            async def download_request(self, request, spider):
                raise ConnectionResetError('boom')

        dl.handlers = _FailingHandler()
        hook = MagicMock(return_value=None)
        self.spider.process_exception = hook
        await dl.fetch(self.request('a.example', '/first'))
        await _settle(dl, ticks=6)
        hook.assert_called_once()
        request, exception = hook.call_args.args
        self.assertEqual(request.url, 'http://a.example/first')
        self.assertIsInstance(exception, ConnectionResetError)


class TestDownloaderRoutingAndConcurrency(unittest.IsolatedAsyncioTestCase):

    def request(self, host, path='/', **meta):
        return Request(f'http://{host}{path}', meta=meta or None)

    async def test_total_concurrency_is_adjustable_without_settings(self):
        dl = make_downloader(CONCURRENT_REQUESTS=16, CONCURRENT_REQUESTS_PER_DOMAIN=8)
        # requests are only queued here (the pump is not started)
        for i in range(17):
            await dl.fetch(self.request('a.example', f'/{i}'))
        self.assertTrue(dl.needs_backout())  # 17 queued >= CONCURRENT_REQUESTS

        dl.set_total_concurrency(40)
        self.assertFalse(dl.needs_backout())
        # the settings object is frozen: it must not have been touched
        self.assertEqual(dl.settings.getint('CONCURRENT_REQUESTS'), 16)

    async def test_total_concurrency_rescales_slots(self):
        dl = make_downloader(CONCURRENT_REQUESTS=16, CONCURRENT_REQUESTS_PER_DOMAIN=8)
        await dl.fetch(self.request('a.example'))
        self.assertEqual(dl.slots['a.example'].concurrency, 8)

        dl.set_total_concurrency(32)   # 2x the initial CONCURRENT_REQUESTS
        self.assertEqual(dl.slots['a.example'].concurrency, 16)
        await dl.fetch(self.request('b.example'))
        self.assertEqual(dl.slots['b.example'].concurrency, 16)

        dl.set_total_concurrency(2)    # scaled down, but never below 1
        self.assertEqual(dl.slots['a.example'].concurrency, 1)

    async def test_browser_handler_is_created_lazily(self):
        dl = make_downloader()
        self.assertIsNone(dl.browser_handler)

        await dl.fetch(self.request('a.example'))
        self.assertIs(dl._get_handler(self.request('a.example')), dl.handlers)
        self.assertIsNone(dl.browser_handler)  # plain HTTP request: nothing loaded

        handler = dl._get_handler(self.request('a.example', playwright=True))
        self.assertIsInstance(handler, PlaywrightDownloadHandler)
        self.assertIs(dl.browser_handler, handler)
        self.assertIs(dl._get_handler(self.request('b.example', playwright=True)), handler)
        await dl.close()

    async def test_missing_playwright_raises_not_configured_without_importing_it(self):
        dl = make_downloader()
        dl.engine = SimpleNamespace(_handle_downloader_output=AsyncMock())
        await dl.open(dl.crawler.spider, dl.engine)
        dl.handlers.gate.set()
        # simulate a machine without Playwright whatever this one has installed
        with patch.dict(sys.modules, {'playwright.async_api': None}):
            await dl.fetch(self.request('a.example', playwright=True))
            await _settle(dl, ticks=6)
        outputs = [call.args[0] for call in dl.engine._handle_downloader_output.call_args_list]
        self.assertEqual(len(outputs), 1)
        self.assertIsInstance(outputs[0], NotConfigured)
        self.assertIn('Playwright is not installed', str(outputs[0]))
        # the failed request released both its slot and the page counter
        self.assertEqual(dl.transferring_count(), 0)
        self.assertEqual(dl.browser_active, set())
        await dl.close()


class _TimingHandler:
    """Download handler that answers at once and notes when it was asked."""

    def __init__(self):
        self.starts = []

    async def download_request(self, request, spider):
        self.starts.append(time.monotonic())
        return TextResponse(request.url, status=200, body=b'ok')


class TestDownloaderDelayPrecision(unittest.IsolatedAsyncioTestCase):
    """A slot keeps its delay to a few milliseconds: the queue pump wakes up as soon as it runs out."""

    def request(self, url, **meta):
        return Request(url, meta=meta or None)

    async def test_a_short_delay_is_kept(self):
        dl = make_downloader(CONCURRENT_REQUESTS_PER_DOMAIN=1, RANDOMIZE_DOWNLOAD_DELAY=False,
                             DOWNLOAD_DELAY=0.05)
        handler = dl.handlers = _TimingHandler()
        try:
            await dl.open(dl.crawler.spider, dl.engine)
            for n in range(3):
                await dl.fetch(self.request(f'http://a.example/{n}'))
            await _settle(dl, ticks=4)
        finally:
            await dl.close()
        self.assertEqual(len(handler.starts), 3)
        for earlier, later in zip(handler.starts, handler.starts[1:]):
            self.assertGreater(later - earlier, 0.03)
            self.assertLess(later - earlier, 0.09)

    async def test_the_pump_only_wakes_up_early_for_a_delay_that_runs_out(self):
        dl = make_downloader()
        # nothing queued: the whole period
        self.assertEqual(dl._pause(), Downloader.QUEUE_POLL_INTERVAL)
        await dl.fetch(self.request('http://a.example/1'))
        slot = dl.slots['a.example']
        # no delay to wait for: the whole period
        self.assertEqual(dl._pause(), Downloader.QUEUE_POLL_INTERVAL)
        # a delay that runs out far from now: still the whole period
        slot.delay = 30
        slot.next_start_time = time.monotonic() + 10
        self.assertEqual(dl._pause(), Downloader.QUEUE_POLL_INTERVAL)
        # one that runs out in 40 ms: then (to the float's last bit)
        slot.next_start_time = time.monotonic() + 0.04
        self.assertGreater(dl._pause(), 0)
        self.assertLess(dl._pause(), 0.041)

    async def test_a_slot_that_cannot_start_is_left_to_the_regular_turns(self):
        dl = make_downloader(CONCURRENT_REQUESTS_PER_DOMAIN=1)
        await dl.fetch(self.request('http://a.example/1'))
        slot = dl.slots['a.example']
        # woken up for its delay, but its only room is taken: one early look, no more
        slot.transferring.add(slot.queue[0])
        slot.next_start_time = time.monotonic() + 0.02
        self.assertLess(dl._pause(), 0.021)
        slot.next_start_time = time.monotonic() - 0.01
        self.assertEqual(dl._pause(), Downloader.QUEUE_POLL_INTERVAL)

    async def test_the_pause_is_never_shorter_than_the_minimum(self):
        dl = make_downloader()
        await dl.fetch(self.request('http://a.example/1'))
        # a delay that is over, or nearly: a short look rather than a busy loop
        dl.slots['a.example'].next_start_time = time.monotonic() + 0.001
        self.assertEqual(dl._pause(), Downloader.MIN_POLL_INTERVAL)


if __name__ == '__main__':
    unittest.main()


class TestDownloaderHandlerSetting(unittest.IsolatedAsyncioTestCase):
    """The handler is the one DOWNLOAD_HANDLER names once the crawler settings are final."""

    async def test_handler_setting_is_honoured_without_a_project(self):
        # no settings module here: DOWNLOAD_HANDLER is only set in code
        crawler = call_grace_instance(
            Crawler, _SlotsSpider,
            settings=Settings({'DOWNLOAD_HANDLER':
                               'aiofox.core.downloader.handlers.aiohttp.AioHttpDownloadHandler'}))
        downloader = call_grace_instance(Downloader, crawler)
        self.assertIsInstance(downloader.handlers, AioHttpDownloadHandler)
        await downloader.handlers.close()

    async def test_spider_custom_settings_select_the_handler(self):
        class _AioHttpSpider(_SlotsSpider):
            name = 'aiohttp_handler'
            custom_settings = {'DOWNLOAD_HANDLER':
                               'aiofox.core.downloader.handlers.aiohttp.AioHttpDownloadHandler'}

        crawler = call_grace_instance(Crawler, _AioHttpSpider, settings=Settings())
        downloader = call_grace_instance(Downloader, crawler)
        self.assertIsInstance(downloader.handlers, AioHttpDownloadHandler)
        await downloader.handlers.close()

"""AutoThrottleMiddleware: the pause between two requests of a domain follows
the latency of its responses, and a refusal costs a longer one. The unit
tests drive the middleware by hand, on a real downloader, with a fake clock;
the last class runs real crawls through the local test site."""
import asyncio
import contextlib
import unittest
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

from aiofox import call_grace_instance
from aiofox.core.downloader import Downloader
from aiofox.crawler import Crawler
from aiofox.http import Request
from aiofox.http.response.text import TextResponse
from aiofox.libs.downloadermiddlewares import autothrottle
from aiofox.libs.downloadermiddlewares.autothrottle import AutoThrottleMiddleware
from aiofox.settings import Settings
from aiofox.spider import Spider
from aiofox.utils.log import LogFormatter, logger

from test_crawl_e2e import _CrawlCase


def setUpModule():
    LogFormatter.get_logger(logger, settings=Settings({'LOG_LEVEL': 'CRITICAL'}))


class _Spider(Spider):
    name = 'throttle'

    async def parse(self, response):
        yield


# a window of four responses; a latency below the target (1 s) counts as the target
ON = {'AUTOTHROTTLE_ENABLED': True, 'AUTOTHROTTLE_WINDOW_SIZE': 4, 'LOG_LEVEL': 'CRITICAL'}


class _Clock:
    """A clock the tests move by hand."""

    def __init__(self):
        self.now = 1000.0

    def __call__(self):
        return self.now


def make_downloader(**settings):
    """A real downloader holding the middlewares its manager built from *settings*."""
    crawler = call_grace_instance(Crawler, _Spider, settings=Settings({'LOG_LEVEL': 'CRITICAL', **settings}))
    downloader = call_grace_instance(Downloader, crawler)
    crawler.engine = SimpleNamespace(downloader=downloader)
    return downloader, crawler


def make_throttle(**settings):
    """The AutoThrottle middleware as the downloader's manager built it."""
    downloader, crawler = make_downloader(**ON, **settings)
    middleware = next(mw for mw in downloader.middleware.middlewares
                      if isinstance(mw, AutoThrottleMiddleware))
    return middleware, downloader, crawler


async def exchange(middleware, clock, url='http://a.example/1', status=200, latency=0.5, flags=()):
    """One request goes through the middleware, and its response comes back *latency* seconds later."""
    request = Request(url)
    await middleware.process_request(request, None)
    clock.now += latency
    response = TextResponse(url, status=status, body=b'', flags=list(flags))
    return await middleware.process_response(request, response, None)


class TestAutoThrottle(unittest.IsolatedAsyncioTestCase):

    def setUp(self):
        clock = _Clock()
        patcher = patch.object(autothrottle, '_monotonic', clock)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.clock = clock
        self.middleware, self.downloader, self.crawler = make_throttle()
        self.slot = self.downloader._get_slot(Request('http://a.example/1'))

    async def answer(self, count, latency, status=200, **kwargs):
        """*count* responses of the slot's domain, each after *latency* seconds."""
        for _ in range(count):
            await exchange(self.middleware, self.clock, latency=latency, status=status, **kwargs)

    async def test_a_fast_site_is_asked_at_the_target_rate(self):
        # 0.05 s is below the target latency of 1 s: the site is paced as if it took that long,
        # one request every 1 s / 8
        await self.answer(4, latency=0.05)
        self.assertAlmostEqual(self.slot.delay, 0.125)

    async def test_a_slow_site_is_asked_for_less_in_proportion(self):
        await self.answer(4, latency=2.0)
        self.assertAlmostEqual(self.slot.delay, 0.25)

    async def test_the_delay_follows_the_latency_both_ways(self):
        await self.answer(4, latency=2.0)
        await self.answer(4, latency=4.0)
        # a site that got slower is followed at once
        self.assertAlmostEqual(self.slot.delay, 0.5)
        # one that got faster: a tenth of the delay goes per window, not all of it
        await self.answer(4, latency=0.1)
        self.assertAlmostEqual(self.slot.delay, 0.45)
        await self.answer(60, latency=0.1)
        self.assertAlmostEqual(self.slot.delay, 0.125)

    async def test_nothing_happens_before_the_window_is_full(self):
        await self.answer(3, latency=5.0)
        self.assertEqual(self.slot.delay, 0)
        self.assertEqual(self.middleware._delays, {})

    async def test_a_refusal_costs_a_pause(self):
        # never from zero: (1 s / 8) * 2
        await exchange(self.middleware, self.clock, status=503)
        self.assertAlmostEqual(self.slot.delay, 0.25)
        # and each further one doubles what the site is asked to wait
        await exchange(self.middleware, self.clock, status=429)
        self.assertAlmostEqual(self.slot.delay, 0.5)
        self.assertEqual(self.middleware._penalties['a.example'], 2)

    async def test_a_pause_outlives_an_idle_moment_of_the_slot(self):
        # the downloader drops a slot as soon as it is idle -- between a refused response and
        # its retry, for instance -- and makes a new one for the key's next request
        await exchange(self.middleware, self.clock, status=503)
        self.assertAlmostEqual(self.slot.delay, 0.25)
        pump = asyncio.create_task(self.downloader._process_queue(self.crawler.spider))
        try:
            await asyncio.sleep(Downloader.QUEUE_POLL_INTERVAL * 2)
        finally:
            pump.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await pump
        self.assertEqual(self.downloader.slots, {})
        slot = self.downloader._get_slot(Request('http://a.example/1'))
        self.assertIsNot(slot, self.slot)
        # the new slot continues with the pause, so refusals still add up
        await exchange(self.middleware, self.clock, status=503)
        self.assertAlmostEqual(slot.delay, 0.5)

    async def test_what_does_not_count_as_a_refusal(self):
        for status in (200, 301, 403, 404):
            await exchange(self.middleware, self.clock, status=status, latency=1.0)
        self.assertEqual(self.middleware._penalties, {})
        # they are four healthy answers, a full window
        self.assertAlmostEqual(self.slot.delay, 0.125)

    async def test_a_marked_response_and_a_handed_back_request_count(self):
        await exchange(self.middleware, self.clock, flags=['banned'])
        self.assertAlmostEqual(self.slot.delay, 0.25)
        request = Request('http://a.example/2')
        await self.middleware.process_request(request, None)
        handed_back = Request('http://a.example/2', dont_filter=True)
        result = await self.middleware.process_response(request, handed_back, None)
        self.assertIs(result, handed_back)
        self.assertAlmostEqual(self.slot.delay, 0.5)

    async def test_a_transport_error_counts(self):
        request = Request('http://a.example/1')
        await self.middleware.process_request(request, None)
        self.clock.now += 3
        self.assertIsNone(await self.middleware.process_exception(request, TimeoutError(), None))
        self.assertAlmostEqual(self.slot.delay, 0.25)
        # counted once: the failure is over
        response = TextResponse(request.url)
        self.assertIs(await self.middleware.process_response(request, response, None), response)
        self.assertAlmostEqual(self.slot.delay, 0.25)

    async def test_the_pause_never_exceeds_the_ceiling(self):
        middleware, downloader, _ = make_throttle(AUTOTHROTTLE_MAX_DELAY=0.3)
        slot = downloader._get_slot(Request('http://a.example/1'))
        for _ in range(3):
            await exchange(middleware, self.clock, status=503)
        self.assertAlmostEqual(slot.delay, 0.3)

    async def test_download_delay_stays_the_floor(self):
        middleware, downloader, _ = make_throttle(DOWNLOAD_DELAY=0.5)
        slot = downloader._get_slot(Request('http://a.example/1'))
        self.assertEqual(slot.delay, 0.5)
        await exchange(middleware, self.clock, latency=0.05)
        await exchange(middleware, self.clock, latency=0.05)
        await exchange(middleware, self.clock, latency=0.05)
        await exchange(middleware, self.clock, latency=0.05)
        self.assertEqual(slot.delay, 0.5)
        # a refusal starts from the floor
        await exchange(middleware, self.clock, status=503)
        self.assertAlmostEqual(slot.delay, 1.0)

    async def test_a_site_faster_than_the_downloader_can_wait_for(self):
        # 0.01 s / 8 is below what the downloader can keep to: no delay at all is asked for
        middleware, downloader, _ = make_throttle(AUTOTHROTTLE_TARGET_LATENCY=0.01)
        slot = downloader._get_slot(Request('http://a.example/1'))
        for _ in range(4):
            await exchange(middleware, self.clock, latency=0.001)
        self.assertEqual(slot.delay, 0)

    async def test_browser_requests_are_left_alone(self):
        page = Request('http://a.example/page', meta={'playwright': True})
        await self.middleware.process_request(page, None)
        self.clock.now += 30
        response = TextResponse(page.url, flags=['playwright'])
        self.assertIs(await self.middleware.process_response(page, response, None), response)
        self.assertEqual(self.slot.delay, 0)
        self.assertEqual(self.middleware._latencies, {})

    async def test_a_response_from_the_cache_is_left_alone(self):
        request = Request('http://a.example/1')
        await self.middleware.process_request(request, None)
        self.clock.now += 2
        cached = TextResponse(request.url, flags=['cached', 'fresh'])
        await self.middleware.process_response(request, cached, None)
        self.assertEqual(self.slot.delay, 0)
        self.assertEqual(self.middleware._latencies, {})

    async def test_domains_are_paced_apart(self):
        other = self.downloader._get_slot(Request('http://b.example/1'))
        await self.answer(4, latency=4.0)
        await exchange(self.middleware, self.clock, url='http://b.example/1', status=500)
        self.assertAlmostEqual(self.slot.delay, 0.5)
        self.assertAlmostEqual(other.delay, 0.25)

    async def test_a_response_to_a_request_that_never_went_through_here(self):
        # the cache answered it, or it failed above this middleware: nothing to adjust
        response = TextResponse('http://gone.example/1')
        request = Request('http://gone.example/1')
        self.assertIs(await self.middleware.process_response(request, response, None), response)
        self.assertIsNone(await self.middleware.process_exception(request, OSError(), None))
        self.assertEqual(self.downloader.slots, {'a.example': self.slot})

    async def test_without_a_downloader_nothing_is_adjusted(self):
        self.crawler.engine = SimpleNamespace(downloader=None)
        await exchange(self.middleware, self.clock, status=503)
        self.assertEqual(self.middleware._penalties, {})
        self.assertEqual(self.slot.delay, 0)

    async def test_the_stats_of_a_crawl(self):
        await self.answer(4, latency=2.0)
        await exchange(self.middleware, self.clock, status=503)
        self.middleware.spider_closed(self.crawler.spider, 'finished')
        stats = self.crawler.stats.get_stats()
        self.assertEqual(stats['autothrottle/a.example/delay'], 0.5)
        self.assertEqual(stats['autothrottle/a.example/latency'], 2.0)
        self.assertEqual(stats['autothrottle/a.example/penalties'], 1)

    async def test_a_slot_without_a_penalty_has_no_penalty_stat(self):
        await self.answer(4, latency=2.0)
        self.middleware.spider_closed(self.crawler.spider, 'finished')
        stats = self.crawler.stats.get_stats()
        self.assertEqual(sorted(key for key in stats if key.startswith('autothrottle/')),
                         ['autothrottle/a.example/delay', 'autothrottle/a.example/latency'])

    async def test_the_settings_are_never_written_to(self):
        with patch.object(self.crawler.settings, 'set', side_effect=AssertionError('frozen settings written')):
            await self.answer(4, latency=2.0)
            await exchange(self.middleware, self.clock, status=503)
        self.assertEqual(self.crawler.settings.getfloat('DOWNLOAD_DELAY'), 0)

    async def test_debug_logs_every_adjustment(self):
        middleware, downloader, _ = make_throttle(AUTOTHROTTLE_DEBUG=True)
        downloader._get_slot(Request('http://a.example/1'))
        middleware.logger = MagicMock()
        await exchange(middleware, self.clock, status=503)
        middleware.logger.log.assert_called_once()
        self.assertEqual(middleware.logger.log.call_args.args[0], 'INFO')
        self.assertEqual(middleware.logger.log.call_args.kwargs['reason'], 'status 503')
        middleware.logger.log.reset_mock()
        # an answer that changes nothing is not worth a line
        await exchange(middleware, self.clock, latency=0.5)
        middleware.logger.log.assert_not_called()


class TestSlotOf(unittest.TestCase):

    def test_the_slot_of_a_request_without_creating_one(self):
        downloader, _ = make_downloader()
        request = Request('http://a.example/1', meta={'download_slot': 'shared'})
        self.assertIsNone(downloader.slot_of(request))
        slot = downloader._get_slot(request)
        self.assertIs(downloader.slot_of(request), slot)
        self.assertEqual(slot.key, 'shared')
        # a browser request has a slot of its own, under a name of its own
        page = Request('http://a.example/page', meta={'playwright': True})
        self.assertIsNone(downloader.slot_of(page))
        browser_slot = downloader._get_slot(page)
        self.assertEqual(browser_slot.key, 'playwright:a.example')
        self.assertIs(downloader.slot_of(page), browser_slot)
        self.assertEqual(set(downloader.slots), {'shared', 'playwright:a.example'})


class _ThrottleSpider(Spider):
    name = 'throttle_e2e'

    def __init__(self, **kwargs):
        super().__init__(**kwargs)
        self.visited = []

    async def parse(self, response):
        self.visited.append(response.url)


class _WarmedUpThrottleSpider(_ThrottleSpider):
    """As its parent, after asking the HTTP handler for one page directly: the first request of
    a crawl pays for creating its HTTP client, and that time is no latency of the site."""

    async def start_requests(self):
        scheme, _, authority = self.start_urls[0].split('/', 3)[:3]
        await self.crawler.engine.downloader.handlers.download_request(
            Request(f'{scheme}//{authority}/ok'), self)
        async for request in super().start_requests():
            yield request


class TestAutoThrottleEndToEnd(_CrawlCase):

    async def test_a_refused_page_slows_the_domain_down(self):
        # both middlewares on: the adaptive one changes the concurrency, the throttle the pause
        crawler, _ = await self.crawl(
            _ThrottleSpider,
            start_urls=[f'{self.base}/flaky', f'{self.base}/a', f'{self.base}/ok'],
            AUTOTHROTTLE_ENABLED=True, ADAPTIVE_CONCURRENCY_ENABLED=True)
        stats = crawler.stats.get_stats()
        # /flaky answers 503 twice and then 200: each refusal doubles the pause (0.125 s -> 0.25 s -> 0.5 s)
        self.assertEqual(self.hits('/flaky'), 3)
        self.assertEqual(stats['autothrottle/127.0.0.1/penalties'], 2)
        self.assertAlmostEqual(stats['autothrottle/127.0.0.1/delay'], 0.5, places=3)
        self.assertEqual(len(crawler.spider.visited), 3)

    async def test_a_slow_site_is_paced_by_its_latency(self):
        crawler, _ = await self.crawl(
            _ThrottleSpider,
            start_urls=[f'{self.base}/slow?secs=0.2&n={n}' for n in range(4)],
            AUTOTHROTTLE_ENABLED=True, AUTOTHROTTLE_WINDOW_SIZE=4, AUTOTHROTTLE_TARGET_LATENCY=0.1)
        stats = crawler.stats.get_stats()
        # the window is the four slow pages: at least the 0.2 s each of them takes
        latency = stats['autothrottle/127.0.0.1/latency']
        self.assertGreaterEqual(latency, 0.2)
        # and the pause is that latency, shared between the 8 requests wanted in flight
        self.assertAlmostEqual(stats['autothrottle/127.0.0.1/delay'], latency / 8, delta=0.0001)

    async def test_a_site_under_the_target_is_not_held_back(self):
        # nine pages, three per window, all answered by a client that is already open: the
        # spider asked the handler for one page first (the first request of a crawl pays for
        # creating the HTTP client, and a pause set once goes away by a tenth per window only)
        pages = ['/a', '/b', '/ok'] * 3
        crawler, _ = await self.crawl(
            _WarmedUpThrottleSpider,
            start_urls=[f'{self.base}{path}?n={n}' for n, path in enumerate(pages)],
            AUTOTHROTTLE_ENABLED=True, AUTOTHROTTLE_WINDOW_SIZE=3, AUTOTHROTTLE_TARGET_LATENCY=0.01)
        stats = crawler.stats.get_stats()
        self.assertEqual(len(crawler.spider.visited), 9)
        self.assertLess(stats['autothrottle/127.0.0.1/latency'], 0.04)
        # 0.01 s / 8 is too short a pause to ask for: none
        self.assertEqual(stats['autothrottle/127.0.0.1/delay'], 0)


if __name__ == '__main__':
    unittest.main()

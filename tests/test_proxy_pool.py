"""The proxy pool: choosing, banning and refreshing proxies; the middleware
that hands them out; crawls of the local server through local proxies."""
import asyncio
import importlib.util
import json
import tempfile
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

from aiofox import exceptions
from aiofox.core.downloader.handlers.aiohttp import AioHttpDownloadHandler
from aiofox.http import Request
from aiofox.http.response.text import TextResponse
from aiofox.libs.downloadermiddlewares.proxypool import ProxyExhausted, ProxyPoolMiddleware
from aiofox.libs.proxypool import Proxy, ProxyPool, normalize, parse_proxy_list, read_proxy_file
from aiofox.libs.statscollectors import MemoryStatsCollector
from aiofox.settings import Settings
from aiofox.signalmanager import SignalManager
from aiofox.spider import Spider
from aiofox.utils.log import LogFormatter, logger

from proxies import ClosedProxy, ForwardProxy, HangingUpProxy, Socks5Server
from test_crawl_e2e import _CrawlCase
from test_handler_connections import make_handler

SPIDER = SimpleNamespace(name='quotes')
TWO = ['http://10.0.0.1:8080', 'http://10.0.0.2:8080']


def setUpModule():
    # the engine logs at import time with the default DEBUG level; keep test output readable
    LogFormatter.get_logger(logger, settings=Settings({'LOG_LEVEL': 'CRITICAL'}))


def collector():
    return MemoryStatsCollector(SimpleNamespace(settings=Settings()))


def answer(url='http://example.com/', status=200):
    return TextResponse(url, status=status, body=b'')


class TestProxy(unittest.TestCase):

    def test_the_label_never_shows_the_credentials(self):
        proxy = Proxy('user:secret@10.0.0.1:8080')
        self.assertEqual(proxy.url, 'http://user:secret@10.0.0.1:8080')
        self.assertEqual((proxy.label, proxy.scheme, proxy.port), ('10.0.0.1:8080', 'http', 8080))
        self.assertNotIn('secret', repr(proxy))

    def test_a_proxy_written_without_its_scheme(self):
        self.assertEqual(Proxy('10.0.0.1:8080', 'socks5').url, 'socks5://10.0.0.1:8080')
        self.assertEqual(Proxy('[::1]:8080').label, '::1:8080')
        # the scheme of the settings is what a bare "host:port" is taken as
        self.assertEqual(normalize(' socks5h://127.0.0.1:1080/ '), 'socks5h://127.0.0.1:1080')

    def test_what_is_refused(self):
        with self.assertRaisesRegex(ValueError, 'Unsupported proxy scheme'):
            Proxy('ftp://10.0.0.1:21')
        with self.assertRaisesRegex(ValueError, 'without a host'):
            Proxy('http://')
        with self.assertRaisesRegex(ValueError, 'invalid port'):
            Proxy('http://10.0.0.1:not-a-port')

    def test_failures_in_a_row_put_a_proxy_out_for_a_while(self):
        proxy = Proxy('10.0.0.1:8080')
        self.assertFalse(proxy.mark_failure(max_failures=2, ban_time=30, now=100))
        self.assertTrue(proxy.mark_failure(max_failures=2, ban_time=30, now=110))
        self.assertFalse(proxy.available(now=139))
        self.assertTrue(proxy.available(now=140))
        # a success wipes the failures out
        proxy.mark_failure(max_failures=2, now=200)
        proxy.mark_success(latency=0.5)
        self.assertEqual((proxy.failures, proxy.latency), (0, 0.5))
        self.assertFalse(proxy.mark_failure(max_failures=2, now=210))

    def test_lists(self):
        self.assertEqual(parse_proxy_list('10.0.0.1:8080\n\n# a comment\n10.0.0.2:8080\n'),
                         ['10.0.0.1:8080', '10.0.0.2:8080'])
        self.assertEqual(parse_proxy_list('["10.0.0.1:8080", "10.0.0.2:8080"]'),
                         ['10.0.0.1:8080', '10.0.0.2:8080'])
        self.assertEqual(parse_proxy_list('{"status": "ok", "data": ["10.0.0.1:8080"]}'), ['10.0.0.1:8080'])
        with self.assertRaises(ValueError):
            parse_proxy_list('{"status": "ok"}')
        with self.assertRaises(ValueError):
            parse_proxy_list('{not json')
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / 'proxies.txt'
            path.write_text('# the proxies\n10.0.0.1:8080\n\n10.0.0.2:8080\n', encoding='utf-8')
            self.assertEqual(read_proxy_file(str(path)), ['10.0.0.1:8080', '10.0.0.2:8080'])


class TestProxyPool(unittest.TestCase):

    def taken(self, pool, count):
        return [pool.take().label for _ in range(count)]

    def test_round_robin(self):
        pool = ProxyPool(['10.0.0.1:8080', '10.0.0.2:8080', '10.0.0.3:8080'])
        self.assertEqual(self.taken(pool, 4), ['10.0.0.1:8080', '10.0.0.2:8080', '10.0.0.3:8080',
                                               '10.0.0.1:8080'])

    def test_a_proxy_left_out_does_not_stop_the_turn(self):
        pool = ProxyPool(['10.0.0.1:8080', '10.0.0.2:8080', '10.0.0.3:8080'])
        pool.get('http://10.0.0.2:8080').disable(60)
        self.assertEqual(self.taken(pool, 3), ['10.0.0.1:8080', '10.0.0.3:8080', '10.0.0.1:8080'])

    def test_random(self):
        import random
        pool = ProxyPool(TWO, strategy='random', rand=random.Random(1))
        self.assertEqual({proxy.label for proxy in (pool.take() for _ in range(20))},
                         {'10.0.0.1:8080', '10.0.0.2:8080'})

    def test_fastest(self):
        pool = ProxyPool(TWO + ['http://10.0.0.3:8080'], strategy='fastest')
        # a proxy that has not been used yet comes last
        self.assertEqual(pool.take().label, '10.0.0.1:8080')
        first, second = pool.get(TWO[0]), pool.get(TWO[1])
        pool.report_success(first, latency=2.0)
        pool.report_success(second, latency=0.5)
        self.assertEqual(pool.take().label, '10.0.0.2:8080')
        pool.report_success(first, latency=0.1)
        self.assertEqual(pool.take().label, '10.0.0.1:8080')

    def test_failures_in_a_row_leave_a_proxy_out_until_its_time_is_up(self):
        pool = ProxyPool(TWO, max_failures=2, ban_time=60)
        first = pool.get(TWO[0])
        now = time.monotonic()
        self.assertFalse(pool.report_failure(first, now))
        self.assertTrue(pool.report_failure(first, now))
        self.assertFalse(first.available(now))
        self.assertTrue(first.available(now + 61))
        self.assertEqual(self.taken(pool, 2), ['10.0.0.2:8080', '10.0.0.2:8080'])

    def test_nothing_to_take(self):
        self.assertIsNone(ProxyPool().take())
        pool = ProxyPool(TWO)
        for proxy in pool:
            proxy.dead = True
        self.assertEqual(pool.counts(), {'total': 2, 'available': 0, 'banned': 0, 'dead': 2})
        self.assertIsNone(pool.take())
        # or everything there is left out on purpose
        pool = ProxyPool(TWO)
        self.assertIsNone(pool.take(exclude=TWO))
        self.assertEqual(pool.take(exclude=TWO[:1]).label, '10.0.0.2:8080')

    def test_the_proxies_come_and_go(self):
        pool = ProxyPool(TWO)
        self.assertEqual(len(pool.add_all(TWO)), 0)
        third = pool.add_all(['10.0.0.3:8080', '10.0.0.3:8080'])
        self.assertEqual([proxy.label for proxy in third], ['10.0.0.3:8080'])
        pool.get(TWO[0]).disable(60)
        added, removed = pool.replace_all([TWO[0], '10.0.0.4:8080'])
        # what stays keeps its record
        self.assertFalse(pool.get(TWO[0]).available())
        self.assertEqual(([proxy.label for proxy in added], [proxy.label for proxy in removed]),
                         (['10.0.0.4:8080'], ['10.0.0.2:8080', '10.0.0.3:8080']))
        self.assertIn(TWO[0], pool)
        self.assertEqual(len(pool), 2)

    def test_an_unknown_strategy_is_refused(self):
        with self.assertRaises(ValueError):
            ProxyPool(TWO, strategy='luck')

    def test_from_settings(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / 'proxies.txt'
            path.write_text('10.0.0.2:8080\n', encoding='utf-8')
            pool = ProxyPool.from_settings(Settings({
                'PROXY_LIST': ['10.0.0.1:8080'], 'PROXY_LIST_FILE': str(path),
                'PROXY_STRATEGY': 'random', 'PROXY_MAX_FAILURES': 5, 'PROXY_BAN_TIME': 10,
                'PROXY_SCHEME': 'https'}))
        self.assertEqual((pool.strategy, pool.max_failures, pool.ban_time, pool.scheme),
                         ('random', 5, 10.0, 'https'))
        self.assertEqual([proxy.label for proxy in pool], ['10.0.0.1:8080', '10.0.0.2:8080'])


class TestProxyPoolMiddleware(unittest.IsolatedAsyncioTestCase):

    def middleware(self, proxies=TWO, **options):
        middleware = ProxyPoolMiddleware(ProxyPool(proxies), stats=collector(), **options)
        middleware.logger = MagicMock()
        return middleware

    def request(self, **meta):
        return Request('http://example.com/a', meta=meta)

    def test_every_request_gets_a_proxy(self):
        middleware = self.middleware()
        first, second = self.request(), self.request()
        middleware.process_request(first, SPIDER)
        middleware.process_request(second, SPIDER)
        self.assertEqual((first.meta['proxy'], second.meta['proxy']), (TWO[0], TWO[1]))
        self.assertTrue(first.meta['proxy_pool'])
        self.assertEqual(middleware.stats.get_value('proxy/assigned'), 2)

    def test_a_request_may_stay_away_from_the_pool(self):
        middleware = self.middleware()
        request = self.request(dont_use_proxy=True)
        middleware.process_request(request, SPIDER)
        self.assertNotIn('proxy', request.meta)
        self.assertEqual(middleware.stats.get_value('proxy/assigned'), None)

    def test_the_spider_may_choose_a_proxy_of_its_own(self):
        middleware = self.middleware()
        request = self.request(proxy='http://mine:8080')
        middleware.process_request(request, SPIDER)
        self.assertEqual(request.meta['proxy'], 'http://mine:8080')
        self.assertNotIn('proxy_pool', request.meta)
        # its answer is nobody's business of the pool
        middleware.process_response(request, answer(), SPIDER)
        self.assertEqual(middleware.stats.get_value('proxy/success/mine:8080'), None)

    def test_an_answered_request_is_a_success(self):
        middleware = self.middleware()
        request = self.request()
        middleware.process_request(request, SPIDER)
        middleware.process_response(request, answer(), SPIDER)
        self.assertGreaterEqual(middleware.pool.get(TWO[0]).latency, 0.0)
        self.assertEqual(middleware.stats.get_value('proxy/success/10.0.0.1:8080'), 1)

    def test_a_proxy_asking_for_its_credentials_counts_as_a_failure(self):
        middleware = self.middleware(proxies=TWO[:1])
        request = self.request()
        middleware.process_request(request, SPIDER)
        middleware.process_response(request, answer(status=407), SPIDER)
        self.assertEqual(middleware.stats.get_value('proxy/failure/10.0.0.1:8080'), 1)

    def test_a_failed_proxy_is_swapped_at_once(self):
        three = TWO + ['http://10.0.0.3:8080']
        middleware = self.middleware(proxies=three, retry_times=2)
        request = self.request()
        middleware.process_request(request, SPIDER)
        retry = middleware.process_exception(request, exceptions.TimeoutError('too long'), SPIDER)
        # a new request, with the proxy that failed left out of the choice
        self.assertIsInstance(retry, Request)
        self.assertTrue(retry.dont_filter)
        self.assertEqual(retry.meta['proxy_failed'], three[:1])
        middleware.process_request(retry, SPIDER)
        self.assertEqual(retry.meta['proxy'], three[1])
        retry = middleware.process_exception(retry, exceptions.ConnectionError('refused'), SPIDER)
        self.assertEqual(retry.meta['proxy_failed'], three[:2])
        middleware.process_request(retry, SPIDER)
        self.assertEqual(retry.meta['proxy'], three[2])
        # the third proxy fails too, one more than PROXY_RETRY_TIMES: the built-in retry takes over
        self.assertIsNone(middleware.process_exception(retry, exceptions.ConnectionError('x'), SPIDER))
        self.assertEqual(retry.meta['proxy_failed'], three)
        self.assertEqual(middleware.stats.get_value('proxy/retried'), 2)
        self.assertEqual(middleware.stats.get_value('proxy/failure/10.0.0.1:8080'), 1)
        self.assertEqual(middleware.stats.get_value('proxy/failure/10.0.0.3:8080'), 1)

    def test_other_failures_are_left_to_the_middlewares_inside(self):
        middleware = self.middleware()
        request = self.request()
        middleware.process_request(request, SPIDER)
        self.assertIsNone(middleware.process_exception(request, ValueError('bug'), SPIDER))
        self.assertNotIn('proxy_failed', request.meta)

    def test_the_request_fails_when_nothing_is_left(self):
        middleware = self.middleware(proxies=TWO[:1], retry_times=0)
        pool_proxy = middleware.pool.get(TWO[0])
        for _ in range(middleware.pool.max_failures):
            pool_proxy.mark_failure()
        with self.assertRaises(ProxyExhausted):
            middleware.process_request(self.request(), SPIDER)
        self.assertIsInstance(ProxyExhausted('x'), exceptions.IgnoreRequest)
        self.assertEqual(middleware.stats.get_value('proxy/exhausted'), 1)

    def test_the_request_goes_out_alone_when_nothing_is_left(self):
        middleware = self.middleware(proxies=TWO[:1], on_exhausted='direct')
        request = self.request(proxy=TWO[0], proxy_pool=True)
        # every proxy has been tried already
        request.meta['proxy_failed'] = [TWO[0]]
        self.assertIsNone(middleware.process_request(request, SPIDER))
        self.assertEqual(request.meta, {'proxy_failed': [TWO[0]]})

    def test_an_unknown_choice_for_when_nothing_is_left_is_refused(self):
        with self.assertRaises(ValueError):
            ProxyPoolMiddleware(ProxyPool(), on_exhausted='wait')

    def crawler(self, **settings):
        crawler = SimpleNamespace(settings=Settings({'PROXY_POOL_ENABLED': True, **settings}),
                                  stats=collector())
        crawler.signals = SignalManager(crawler)
        return crawler

    def test_the_pool_is_on_the_crawler(self):
        crawler = self.crawler(PROXY_LIST=['10.0.0.1:8080'], PROXY_RETRY_TIMES=0, PROXY_ON_EXHAUSTED='direct')
        middleware = ProxyPoolMiddleware.from_crawler(crawler)
        self.assertIs(crawler.proxy_pool, middleware.pool)
        self.assertEqual((middleware.retry_times, middleware.on_exhausted), (0, 'direct'))

    def test_it_stays_out_of_the_way_unless_enabled(self):
        with self.assertRaises(exceptions.NotConfigured):
            ProxyPoolMiddleware.from_crawler(self.crawler(PROXY_POOL_ENABLED=False))

    def test_an_empty_pool_with_nothing_to_fill_it_is_said(self):
        with patch.object(ProxyPoolMiddleware, 'logger', MagicMock(), create=True) as logged:
            ProxyPoolMiddleware.from_crawler(self.crawler())
        logged.warning.assert_called_once()
        self.assertIn('PROXY_LIST', logged.warning.call_args.args[0])
    async def test_the_list_is_read_again(self):
        middleware = self.middleware()
        middleware.list_url = 'http://proxies.example/list'
        with patch.object(middleware, '_fetch', AsyncMock(return_value='["10.0.0.3:8080"]')):
            # one proxy came, the two that were there are gone
            self.assertEqual(await middleware.refresh(), (1, 2))
        self.assertEqual([proxy.label for proxy in middleware.pool], ['10.0.0.3:8080'])
        self.assertEqual(middleware.stats.get_value('proxy/refresh/added'), 1)
        self.assertEqual(middleware.stats.get_value('proxy/refresh/removed'), 2)
        # what cannot be read is said, and nothing changes
        with patch.object(middleware, '_fetch', AsyncMock(side_effect=OSError('down'))):
            self.assertIsNone(await middleware.refresh())
        middleware.logger.warning.assert_called_once()


class ListSpider(Spider):
    name = 'e2e_proxy_list'
    custom_settings = {'SPIDER_IDLE': False}

    async def parse(self, response):
        for href in response.css('a::attr(href)').getall():
            yield response.follow(href, self.parse)


class AwayFromThePoolSpider(ListSpider):
    """Not one of its requests goes through the pool."""

    async def start_requests(self):
        for url in self.start_urls:
            yield Request(url, meta={'dont_use_proxy': True})

    async def parse(self, response):
        for href in response.css('a::attr(href)').getall():
            yield response.follow(href, self.parse, meta={'dont_use_proxy': True})


class TestSocksWithAiohttp(unittest.IsolatedAsyncioTestCase):
    """The aiohttp handler goes through a SOCKS proxy with aiohttp-socks, and says so without it."""

    async def test_without_the_package_the_request_fails_saying_what_to_install(self):
        handler = make_handler(AioHttpDownloadHandler)
        self.addAsyncCleanup(handler.close)
        with patch.dict('sys.modules', {'aiohttp_socks': None}):
            with self.assertRaisesRegex(exceptions.NotConfigured, 'aiofox\\[socks\\]'):
                await handler.download_request(
                    Request('http://example.com/', meta={'proxy': 'socks5://127.0.0.1:1080'}), SPIDER)


class SingleSpider(Spider):
    """Fetches what it is given and follows no link."""
    name = 'e2e_proxy_single'
    custom_settings = {'SPIDER_IDLE': False}

    async def parse(self, response):
        pass


class LingerSpider(ListSpider):
    """Keeps the crawl going for a moment."""

    async def parse(self, response):
        await asyncio.sleep(0.5)
        for href in response.css('a::attr(href)').getall():
            yield response.follow(href, self.parse)


class TestProxyPoolEndToEnd(_CrawlCase):

    def setUp(self):
        super().setUp()
        self.proxy = ForwardProxy()
        self.addCleanup(self.proxy.close)
        self.hanging = HangingUpProxy()
        self.addCleanup(self.hanging.close)

    async def fetch(self, url, **settings):
        """One page, through the pool; returns the crawler."""
        crawler, _ = await self.crawl(SingleSpider, [url], SPIDER_IDLE=False, PROXY_POOL_ENABLED=True, **settings)
        return crawler

    async def test_a_crawl_goes_through_the_proxies(self):
        crawler, _ = await self.crawl(
            ListSpider, [f'{self.base}/job'], SPIDER_IDLE=False, PROXY_POOL_ENABLED=True,
            PROXY_LIST=[self.proxy.url])
        # the listing and the twelve pages it links to, all through the proxy
        self.assertEqual(len(self.proxy.log), 13)
        self.assertEqual(self.hits('/job/12'), 1)
        self.assertIs(crawler.proxy_pool.get(self.proxy.url).__class__, Proxy)
        stats = crawler.stats.get_stats()
        self.assertEqual(stats.get('proxy/assigned'), 13)
        self.assertEqual(stats.get(f'proxy/success/127.0.0.1:{self.proxy.port}'), 13)

    async def test_the_proxies_take_turns(self):
        other = ForwardProxy()
        self.addCleanup(other.close)
        await self.crawl(
            ListSpider, [f'{self.base}/job'], SPIDER_IDLE=False, PROXY_POOL_ENABLED=True,
            PROXY_LIST=[self.proxy.url, other.url])
        self.assertEqual((len(self.proxy.log), len(other.log)), (7, 6))

    async def test_a_dead_proxy_is_swapped_at_once(self):
        crawler, _ = await self.crawl(
            ListSpider, [f'{self.base}/job'], SPIDER_IDLE=False, PROXY_POOL_ENABLED=True,
            PROXY_LIST=[self.hanging.url, self.proxy.url], PROXY_MAX_FAILURES=1)
        self.assertEqual(self.hits('/job/12'), 1)
        self.assertGreater(self.hanging.hung_up, 0)
        self.assertEqual(len(self.proxy.log), 13)
        stats = crawler.stats.get_stats()
        # one failure was enough to leave the dead proxy out for the rest of the crawl
        self.assertEqual(stats.get(f'proxy/failure/127.0.0.1:{self.hanging.port}'), 1)
        self.assertEqual(stats.get('proxy/retried'), 1)
        self.assertEqual(stats.get('retry/count', 0), 0)

    async def test_a_proxy_that_refuses_connections_is_swapped_too(self):
        closed = ClosedProxy()
        self.addCleanup(closed.close)
        crawler = await self.fetch(
            f'{self.base}/ok', PROXY_LIST=[closed.url, self.proxy.url], PROXY_MAX_FAILURES=1)
        self.assertEqual(self.hits('/ok'), 1)
        self.assertEqual(len(self.proxy.log), 1)
        self.assertEqual(crawler.stats.get_stats().get(f'proxy/failure/127.0.0.1:{closed.port}'), 1)

    async def test_every_handler_takes_its_proxy_from_the_pool(self):
        for name, handler, _ in proxy_handlers():
            with self.subTest(handler=name):
                before = len(self.proxy.log)
                await self.fetch(f'{self.base}/ok', PROXY_LIST=[self.proxy.url], DOWNLOAD_HANDLER=handler)
                self.assertEqual(len(self.proxy.log) - before, 1)
        self.assertEqual(self.hits('/ok'), len(proxy_handlers()))

    async def test_the_request_fails_when_nothing_is_left(self):
        crawler, _ = await self.crawl(
            ListSpider, [f'{self.base}/job'], SPIDER_IDLE=False, LOG_LEVEL='CRITICAL',
            PROXY_POOL_ENABLED=True, PROXY_LIST=[self.hanging.url], PROXY_MAX_FAILURES=1,
            PROXY_RETRY_TIMES=1, RETRY_ENABLED=False)
        # the first request went out to the dead proxy only: nothing reached the server
        self.assertEqual(self.hits('/job'), 0)
        self.assertEqual(crawler.stats.get_stats().get('proxy/exhausted'), 1)

    async def test_the_requests_go_out_alone_when_nothing_is_left(self):
        crawler, _ = await self.crawl(
            ListSpider, [f'{self.base}/job'], SPIDER_IDLE=False, PROXY_POOL_ENABLED=True,
            PROXY_LIST=[self.hanging.url], PROXY_MAX_FAILURES=1, PROXY_ON_EXHAUSTED='direct')
        self.assertEqual(self.hits('/job/12'), 1)
        self.assertEqual(crawler.stats.get_stats().get('proxy/exhausted'), 13)

    async def test_a_request_may_stay_away_from_the_pool(self):
        await self.crawl(
            AwayFromThePoolSpider, [f'{self.base}/job'], SPIDER_IDLE=False, PROXY_POOL_ENABLED=True,
            PROXY_LIST=[self.proxy.url])
        self.assertEqual((self.hits('/job/12'), self.proxy.log), (1, []))

    async def test_the_proxies_come_from_an_address(self):
        self.server.proxies_text = json.dumps([self.proxy.url])
        crawler, _ = await self.crawl(
            ListSpider, [f'{self.base}/job'], SPIDER_IDLE=False, PROXY_POOL_ENABLED=True,
            PROXY_LIST_URL=f'{self.base}/proxies')
        # read before the first request went out, the pool being empty
        self.assertEqual(len(self.proxy.log), 13)
        self.assertEqual(crawler.stats.get_stats().get('proxy/refresh/added'), 1)

    async def test_the_health_check_puts_a_proxy_out_for_good(self):
        crawler, _ = await self.crawl(
            LingerSpider, [f'{self.base}/job/1'], SPIDER_IDLE=False, PROXY_POOL_ENABLED=True,
            PROXY_LIST=[self.hanging.url, self.proxy.url], PROXY_HEALTHCHECK_URL=f'{self.base}/ok',
            PROXY_HEALTHCHECK_INTERVAL=0.05, PROXY_HEALTHCHECK_FAILS=3)
        self.assertTrue(crawler.proxy_pool.get(self.hanging.url).dead)
        self.assertFalse(crawler.proxy_pool.get(self.proxy.url).dead)
        self.assertEqual(crawler.stats.get_stats().get('proxy/evicted'), 1)

    async def test_socks_proxies(self):
        socks = Socks5Server()
        self.addCleanup(socks.close)
        port = self.server.server_port
        for scheme, host in (('socks5', '127.0.0.1'), ('socks5h', 'localhost')):
            # with socks5h the proxy is the one that resolves the name
            for name, handler in socks_handlers():
                with self.subTest(handler=name, scheme=scheme):
                    before = len(socks.log)
                    await self.fetch(f'http://{host}:{port}/ok', PROXY_LIST=[f'127.0.0.1:{socks.port}'],
                                     PROXY_SCHEME=scheme, DOWNLOAD_HANDLER=handler)
                    # one connection asked for, to the port of the test server
                    self.assertEqual(len(socks.log) - before, 1)
                    self.assertEqual(socks.log[-1][1], port)
        self.assertEqual(self.hits('/ok'), 2 * len(socks_handlers()))


def proxy_handlers():
    """Every HTTP handler whose library is installed, with the SOCKS package it needs."""
    handlers = [
        ('httpx', 'aiofox.core.downloader.handlers.httpx.HttpxDownloadHandler', 'socksio'),
        ('aiohttp', 'aiofox.core.downloader.handlers.aiohttp.AioHttpDownloadHandler', 'aiohttp_socks'),
        ('requests', 'aiofox.core.downloader.handlers.requests.RequestsDownloadHandler', 'socks'),
    ]
    if importlib.util.find_spec('curl_cffi') is not None:
        handlers.append(('curl_cffi', 'aiofox.core.downloader.handlers.curl_cffi.CurlCffiDownloadHandler', None))
    return handlers


def socks_handlers():
    """The handlers that can go through a SOCKS proxy here."""
    return [(name, handler) for name, handler, package in proxy_handlers()
            if package is None or importlib.util.find_spec(package) is not None]


if __name__ == '__main__':
    unittest.main()

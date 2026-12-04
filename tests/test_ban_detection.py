"""Ban detection: the rules that mark a response as refused, the ways out of
such a response (later, through another proxy, in the browser, the spider's
own), and crawls of the local server that get refused."""
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

from aiofox.http import Request
from aiofox.http.response.text import TextResponse
from aiofox.libs.downloadermiddlewares import bandetect
from aiofox.libs.downloadermiddlewares.bandetect import BanDetectionMiddleware
from aiofox.libs.proxypool import ProxyPool
from aiofox.libs.statscollectors import MemoryStatsCollector
from aiofox.settings import Settings
from aiofox.spider import Spider
from aiofox.utils.log import LogFormatter, logger

from proxies import ForwardProxy
from test_builtin_middlewares import HTML, SPIDER, make_middleware
from test_crawl_e2e import _CrawlCase, playwright_available

URL = 'http://example.com/page'
TWO = ['http://10.0.0.1:8080', 'http://10.0.0.2:8080']
REFUSED = b'<html><body><h1>Forbidden</h1></body></html>'
CAPTCHA = b'<html><body><form id="captcha">Verify you are human</form></body></html>'


def setUpModule():
    # the engine logs at import time with the default DEBUG level; keep test output readable
    LogFormatter.get_logger(logger, settings=Settings({'LOG_LEVEL': 'CRITICAL'}))


def collector():
    return MemoryStatsCollector(SimpleNamespace(settings=Settings()))


def refused(url=URL, status=403, body=REFUSED, headers=None, request=None, flags=None):
    return TextResponse(url, status=status, headers=headers or dict(HTML), body=body, flags=flags, request=request)


def spider(**hooks):
    """A stand-in spider with the hooks it is given, and nothing else."""
    return SimpleNamespace(name='quotes', **hooks)


class TestBanDetectionMiddleware(unittest.IsolatedAsyncioTestCase):

    def middleware(self, **options):
        middleware = BanDetectionMiddleware(stats=collector(), **options)
        middleware.logger = MagicMock()
        return middleware

    def request(self, url=URL, **meta):
        return Request(url, meta=meta)

    async def test_a_refused_status_is_marked(self):
        middleware = self.middleware(status_codes=[403, 429])
        for status in (403, 429):
            with self.subTest(status=status):
                request = self.request()
                response = refused(status=status, request=request)
                self.assertIs(await middleware.process_response(request, response, SPIDER), response)
                self.assertEqual(response.ban_reason, f'status_{status}')
                self.assertEqual(response.flags, ['banned', f'banned_status_{status}'])
        stats = middleware.stats.get_stats()
        self.assertEqual(stats.get('ban/detected'), 2)
        self.assertEqual(stats.get('ban/reason/status_403'), 1)
        self.assertEqual(stats.get('ban/reason/status_429'), 1)

    async def test_an_ordinary_response_is_left_alone(self):
        middleware = self.middleware(status_codes=[403], patterns=['captcha'], selectors=['#captcha'])
        request = self.request()
        response = TextResponse(URL, headers=dict(HTML), body=b'<html><body><h1>A page</h1></body></html>', request=request)
        self.assertIs(await middleware.process_response(request, response, SPIDER), response)
        self.assertIsNone(response.ban_reason)
        self.assertEqual(response.flags, [])
        self.assertEqual(middleware.stats.get_stats(), {})

    async def test_a_pattern_in_the_body(self):
        middleware = self.middleware(patterns=[r'verify you are human', r'ACCESS DENIED'])
        for body in (b'<p>Please verify you are human</p>', b'access denied', b'{"error": "Access Denied"}'):
            with self.subTest(body=body):
                response = refused(status=200, body=body)
                await middleware.process_response(self.request(), response, SPIDER)
                self.assertEqual(response.ban_reason, 'pattern')
                self.assertEqual(response.flags, ['banned', 'banned_pattern'])

    async def test_a_selector_in_the_html(self):
        middleware = self.middleware(selectors=['#captcha', 'form.g-recaptcha'])
        response = refused(status=200, body=CAPTCHA)
        await middleware.process_response(self.request(), response, SPIDER)
        self.assertEqual(response.ban_reason, 'selector')
        self.assertEqual(response.flags, ['banned', 'banned_selector'])
        # the same markup in something that is not a page does not count, nor does a page without it
        as_json = refused(status=200, body=b'{"html": "<form id=\\"captcha\\"></form>"}',
                          headers={'Content-Type': 'application/json'})
        await middleware.process_response(self.request(), as_json, SPIDER)
        self.assertIsNone(as_json.ban_reason)
        plain = refused(status=200, body=b'<html><body><h1>A page</h1></body></html>')
        await middleware.process_response(self.request(), plain, SPIDER)
        self.assertIsNone(plain.ban_reason)

    async def test_the_spider_may_know_better(self):
        def not_this_one(response):
            return False if 'Forbidden' in response.text else None

        async def knows(response):
            return 'are human' in response.text

        middleware = self.middleware(status_codes=[403])
        request = self.request()
        # "not banned" wins over the status code
        response = refused(request=request)
        self.assertIs(await middleware.process_response(request, response, spider(is_banned=not_this_one)), response)
        self.assertIsNone(response.ban_reason)
        self.assertEqual(response.flags, [])
        # "banned" is a reason of its own, from a coroutine function too
        captcha = refused(status=200, body=CAPTCHA)
        await middleware.process_response(self.request(), captcha, spider(is_banned=knows))
        self.assertEqual(captcha.ban_reason, 'spider')
        self.assertEqual(captcha.flags, ['banned', 'banned_spider'])
        self.assertEqual(middleware.stats.get_value('ban/reason/spider'), 1)
        # no opinion: the rules decide
        other = refused(body=b'<html><body><h1>No</h1></body></html>')
        await middleware.process_response(self.request(), other, spider(is_banned=not_this_one))
        self.assertEqual(other.ban_reason, 'status_403')

    async def test_a_request_may_stay_out_of_it(self):
        middleware = self.middleware(action='retry')
        request = self.request(dont_detect_ban=True)
        response = refused(request=request)
        with patch.object(bandetect, '_sleep', AsyncMock()) as slept:
            self.assertIs(await middleware.process_response(request, response, SPIDER), response)
        slept.assert_not_awaited()
        self.assertIsNone(response.ban_reason)
        self.assertEqual(response.flags, [])
        self.assertEqual(middleware.stats.get_stats(), {})

    async def test_nothing_is_fetched_again_by_default(self):
        middleware = self.middleware(status_codes=[403])
        request = self.request()
        response = refused(request=request)
        with patch.object(bandetect, '_sleep', AsyncMock()) as slept:
            self.assertIs(await middleware.process_response(request, response, SPIDER), response)
        slept.assert_not_awaited()
        self.assertEqual(response.ban_reason, 'status_403')
        self.assertNotIn('ban_diverted/retry', middleware.stats.get_stats())

    async def test_the_request_is_fetched_again_later(self):
        middleware = self.middleware(status_codes=[403], action='retry', retry_delay=5)
        request = self.request()
        with patch.object(bandetect, '_sleep', AsyncMock()) as slept:
            again = await middleware.process_response(request, refused(request=request), SPIDER)
        slept.assert_awaited_once_with(5)
        self._is_the_same_request_again(again, request, 'status_403')
        self.assertEqual(middleware.stats.get_value('ban/diverted/retry'), 1)

    async def test_a_retry_after_header_makes_the_wait_longer(self):
        middleware = self.middleware(status_codes=[429, 503], action='retry', retry_delay=5, max_after=60)
        waits = []
        for status, headers, expected in ((429, {'Retry-After': '12'}, 12), (503, {'Retry-After': '2'}, 5),
                                          (429, {'Retry-After': '3600'}, 60), (429, {}, 5)):
            with self.subTest(status=status, headers=headers):
                request = self.request()
                response = refused(status=status, headers=dict(HTML, **headers), request=request)
                with patch.object(bandetect, '_sleep', AsyncMock(side_effect=lambda seconds: waits.append(seconds))):
                    await middleware.process_response(request, response, SPIDER)
                self.assertEqual(waits.pop(), expected)

    async def test_the_request_goes_through_another_proxy(self):
        middleware = self.middleware(status_codes=[403], action='proxy', ban_time=7)
        middleware.crawler = SimpleNamespace(proxy_pool=ProxyPool(TWO))
        request = self.request(proxy=TWO[0], proxy_pool=True)
        again = await middleware.process_response(request, refused(request=request), SPIDER)
        # the proxy the site refused is left out for a while, and not picked again for this request;
        # the pool hands out another one when the request comes back
        self.assertFalse(middleware.crawler.proxy_pool.get(TWO[0]).available())
        self.assertTrue(middleware.crawler.proxy_pool.get(TWO[1]).available())
        self.assertEqual(again.meta['proxy_failed'], [TWO[0]])
        self.assertTrue(again.meta['proxy_pool'])
        self._is_the_same_request_again(again, request, 'status_403')
        self.assertEqual(middleware.stats.get_value('ban/diverted/proxy'), 1)

    async def test_without_a_pool_proxy_the_response_is_only_marked(self):
        middleware = self.middleware(status_codes=[403], action='proxy')
        request = self.request()  # no proxy at all: the pool is not even on
        response = refused(request=request)
        for _ in range(2):
            self.assertIs(await middleware.process_response(request, response, SPIDER), response)
        middleware.logger.warning.assert_called_once()
        self.assertIn('PROXY_POOL_ENABLED', middleware.logger.warning.call_args.args[0])
        self.assertEqual(response.ban_reason, 'status_403')
        # a proxy the spider chose is its own business: only what the pool handed out is changed
        middleware.crawler = SimpleNamespace(proxy_pool=ProxyPool(TWO))
        own = self.request(proxy=TWO[0])
        own_response = refused(request=own)
        self.assertIs(await middleware.process_response(own, own_response, SPIDER), own_response)
        self.assertTrue(middleware.crawler.proxy_pool.get(TWO[0]).available())
        self.assertEqual(middleware.stats.get_stats().get('ban/diverted/proxy'), None)

    async def test_the_request_is_fetched_in_the_browser(self):
        middleware = self.middleware(status_codes=[403], action='browser')
        request = self.request(proxy=TWO[0], proxy_pool=True)
        again = await middleware.process_response(request, refused(request=request), SPIDER)
        self._is_the_same_request_again(again, request, 'status_403')
        self.assertTrue(again.meta['playwright'])
        # the browser keeps the proxy the request had, and the pool does not hand out another one
        self.assertEqual(again.meta['playwright_proxy'], TWO[0])
        self.assertEqual(again.meta['proxy'], TWO[0])
        self.assertNotIn('proxy_pool', again.meta)
        self.assertEqual(middleware.stats.get_value('ban/diverted/browser'), 1)

    async def test_what_came_from_the_browser_is_not_sent_back_there(self):
        middleware = self.middleware(status_codes=[403], action='browser')
        request = self.request(playwright=True)
        response = refused(request=request)
        self.assertIs(await middleware.process_response(request, response, SPIDER), response)
        self.assertEqual(response.flags, ['banned', 'banned_status_403'])
        self.assertNotIn('ban/diverted/browser', middleware.stats.get_stats())

    async def test_a_request_is_fetched_again_a_limited_number_of_times(self):
        middleware = self.middleware(status_codes=[403], action='retry', max_divert=2)
        first = self.request()
        with patch.object(bandetect, '_sleep', AsyncMock()):
            again = await middleware.process_response(first, refused(request=first), SPIDER)
            self.assertEqual(again.meta['ban_diverted'], 1)
            # the second time it is fetched again, and the third response goes to the spider as it is
            once_more = await middleware.process_response(again, refused(request=again), SPIDER)
        self.assertEqual(once_more.meta['ban_diverted'], 2)
        last = refused(request=once_more)
        self.assertIs(await middleware.process_response(once_more, last, SPIDER), last)
        self.assertEqual(last.ban_reason, 'status_403')
        middleware.logger.warning.assert_called_once()
        stats = middleware.stats.get_stats()
        self.assertEqual((stats.get('ban/detected'), stats.get('ban/diverted/retry'), stats.get('ban/max_divert')),
                         (3, 2, 1))

    async def test_a_cached_response_is_marked_but_not_fetched_again(self):
        middleware = self.middleware(status_codes=[403], action='retry')
        request = self.request()
        response = refused(request=request, flags=['cached'])
        with patch.object(bandetect, '_sleep', AsyncMock()) as slept:
            self.assertIs(await middleware.process_response(request, response, SPIDER), response)
        slept.assert_not_awaited()
        self.assertEqual(response.flags, ['cached', 'banned', 'banned_status_403'])

    async def test_the_spider_may_say_what_to_fetch_instead(self):
        def elsewhere(response, reason):
            return Request('http://example.com/mirror', meta={'of': response.url})

        async def elsewhere_too(response, reason):
            return [Request('http://example.com/mirror'), Request('http://example.com/api')]

        middleware = self.middleware(status_codes=[403], action='retry')
        request = self.request()
        # one request of the spider's own: it goes out instead, knowing why it comes
        again = await middleware.process_response(
            request, refused(request=request), spider(handle_ban=elsewhere))
        self._knows_it_is_back(again, 'status_403')
        self.assertEqual(again.url, 'http://example.com/mirror')
        self.assertEqual(again.meta['of'], URL)
        self.assertEqual(middleware.stats.get_value('ban/diverted/spider'), 1)
        # several: the first goes back to the engine as the middleware's answer, the others straight to it
        engine = SimpleNamespace(crawl=AsyncMock())
        middleware.crawler = SimpleNamespace(engine=engine)
        request = self.request()
        both = await middleware.process_response(
            request, refused(request=request), spider(handle_ban=elsewhere_too))
        self.assertEqual(both.url, 'http://example.com/mirror')
        engine.crawl.assert_awaited_once()
        self.assertEqual(engine.crawl.call_args.args[0].url, 'http://example.com/api')
        self.assertTrue(engine.crawl.call_args.args[0].dont_filter)
        self.assertEqual(engine.crawl.call_args.args[0].meta['ban_diverted'], 1)
        # nothing to fetch: the response is left alone, marked
        request = self.request()
        response = refused(request=request)
        self.assertIs(await middleware.process_response(
            request, response, spider(handle_ban=lambda response, reason: [])), response)
        # None: BAN_ACTION decides
        request = self.request()
        with patch.object(bandetect, '_sleep', AsyncMock()):
            again = await middleware.process_response(
                request, refused(request=request), spider(handle_ban=lambda response, reason: None))
        self._is_the_same_request_again(again, request, 'status_403')
        # anything else is a mistake of the spider's
        request = self.request()
        with self.assertRaisesRegex(TypeError, 'handle_ban'):
            await middleware.process_response(
                request, refused(request=request), spider(handle_ban=lambda response, reason: 'http://example.com'))

    def test_an_unknown_action_is_refused(self):
        with self.assertRaisesRegex(ValueError, 'BAN_ACTION'):
            BanDetectionMiddleware(action='pray')

    def test_it_is_built_from_the_settings(self):
        middleware = make_middleware(
            BanDetectionMiddleware, BAN_DETECTION_ENABLED=True, BAN_STATUS_CODES='403,503', BAN_PATTERNS=['captcha'],
            BAN_SELECTORS=['#captcha'], BAN_ACTION='proxy', BAN_RETRY_DELAY='0.5', BAN_MAX_DIVERT='3',
            PROXY_BAN_TIME='7')
        self.assertEqual(middleware.status_codes, {403, 503})
        self.assertEqual([pattern.pattern for pattern in middleware.patterns], ['captcha'])
        self.assertEqual(middleware.selectors, ['#captcha'])
        self.assertEqual((middleware.action, middleware.retry_delay, middleware.max_divert, middleware.ban_time),
                         ('proxy', 0.5, 3, 7.0))
        self.assertEqual(middleware.max_after, 60.0)
        self.assertIsNotNone(middleware.crawler)
        self.assertIs(middleware.stats, middleware.crawler.stats)

    def _knows_it_is_back(self, again, reason):
        self.assertIsInstance(again, Request)
        # the request it comes from was seen by the duplicate filter already
        self.assertTrue(again.dont_filter)
        self.assertEqual((again.meta['ban_reason'], again.meta['ban_diverted']), (reason, 1))

    def _is_the_same_request_again(self, again, request, reason):
        self._knows_it_is_back(again, reason)
        self.assertIsNot(again, request)
        self.assertEqual((again.url, again.method, again.callback), (request.url, request.method, request.callback))


class SeenSpider(Spider):
    """Fetches what it is given, follows nothing, and keeps what it got."""
    name = 'e2e_ban'
    custom_settings = {'SPIDER_IDLE': False}

    def __init__(self, seen, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.seen = seen

    async def parse(self, response):
        self.seen.append(response)


class TestBanDetectionEndToEnd(_CrawlCase):

    async def fetch(self, path, spidercls=SeenSpider, **settings):
        """One page fetched with ban detection on; returns what the spider got and the stats."""
        seen = []
        crawler, _ = await self.crawl(spidercls, [f'{self.base}{path}'], spider_kwargs={'seen': seen},
                                      SPIDER_IDLE=False, BAN_DETECTION_ENABLED=True, **settings)
        return seen, crawler.stats.get_stats()

    async def test_a_marked_response_goes_to_the_spider(self):
        seen, stats = await self.fetch('/banned')
        self.assertEqual([(response.status, response.ban_reason) for response in seen], [(403, 'status_403')])
        self.assertEqual(seen[0].flags, ['banned', 'banned_status_403'])
        self.assertEqual((stats.get('ban/detected'), stats.get('ban/reason/status_403')), (1, 1))
        self.assertEqual(self.hits('/banned'), 1)

    async def test_a_captcha_page_is_told_from_the_real_ones(self):
        for settings, reason in (({'BAN_STATUS_CODES': [], 'BAN_PATTERNS': ['verify you are HUMAN']}, 'pattern'),
                                 ({'BAN_STATUS_CODES': [], 'BAN_SELECTORS': ['#captcha']}, 'selector')):
            with self.subTest(reason=reason):
                seen, stats = await self.fetch('/captcha', **settings)
                self.assertEqual([(response.status, response.ban_reason) for response in seen], [(200, reason)])
                self.assertEqual(stats.get(f'ban/reason/{reason}'), 1)
        # and an ordinary page is not
        seen, stats = await self.fetch('/ok', BAN_STATUS_CODES=[], BAN_PATTERNS=['captcha'], BAN_SELECTORS=['#captcha'])
        self.assertEqual([(response.status, response.ban_reason) for response in seen], [(200, None)])
        self.assertEqual(stats.get('ban/detected'), None)

    async def test_the_request_is_fetched_again_later(self):
        seen, stats = await self.fetch('/banned/then?times=2', BAN_ACTION='retry', BAN_RETRY_DELAY=0.01,
                                       BAN_MAX_DIVERT=2)
        # refused twice, allowed the third time: the spider gets the page, never a refusal
        self.assertEqual([(response.status, response.ban_reason, response.flags) for response in seen],
                         [(200, None, [])])
        self.assertEqual(self.hits('/banned/then?times=2'), 3)
        self.assertEqual((stats.get('ban/detected'), stats.get('ban/diverted/retry')), (2, 2))
        self.assertEqual(stats.get('retry/count', 0), 0)

    async def test_what_is_still_refused_goes_to_the_spider(self):
        seen, stats = await self.fetch('/banned', BAN_ACTION='retry', BAN_RETRY_DELAY=0.01)
        self.assertEqual([(response.status, response.ban_reason) for response in seen], [(403, 'status_403')])
        self.assertEqual(self.hits('/banned'), 2)
        self.assertEqual((stats.get('ban/diverted/retry'), stats.get('ban/max_divert')), (1, 1))

    async def test_the_builtin_retry_takes_over_after_the_last_diversion(self):
        # 429 twice, then the page: the first 429 is the ban middleware's, the second one the retry's
        seen, stats = await self.fetch('/banned/then?times=2&status=429', BAN_STATUS_CODES=[429], BAN_ACTION='retry',
                                       BAN_RETRY_DELAY=0.01, RETRY_HTTP_CODES=[429])
        self.assertEqual([(response.status, response.ban_reason) for response in seen], [(200, None)])
        self.assertEqual(self.hits('/banned/then?times=2&status=429'), 3)
        self.assertEqual((stats.get('ban/diverted/retry'), stats.get('ban/max_divert'), stats.get('retry/count')),
                         (1, 1, 1))

    @unittest.skipUnless(playwright_available(), "Playwright is not installed (pip install aiofox[playwright])")
    async def test_the_request_is_fetched_in_the_browser(self):
        seen, stats = await self.fetch('/banned/browser', BAN_ACTION='browser')
        self.assertEqual([(response.status, response.ban_reason, response.flags) for response in seen],
                         [(200, None, ['playwright'])])
        self.assertEqual(self.hits('/banned/browser'), 2)
        self.assertEqual(stats.get('ban/diverted/browser'), 1)

    async def test_the_request_goes_through_another_proxy(self):
        first, second = ForwardProxy(), ForwardProxy()
        for proxy in (first, second):
            self.addCleanup(proxy.close)
        seen, stats = await self.fetch('/banned/then', BAN_ACTION='proxy', PROXY_POOL_ENABLED=True,
                                       PROXY_LIST=[first.url, second.url], PROXY_BAN_TIME=60)
        self.assertEqual([(response.status, response.ban_reason) for response in seen], [(200, None)])
        # the proxy the site refused is left out, and the request came back through the other one
        self.assertEqual((len(first.log), len(second.log)), (1, 1))
        self.assertEqual(stats.get('ban/diverted/proxy'), 1)


if __name__ == '__main__':
    unittest.main()

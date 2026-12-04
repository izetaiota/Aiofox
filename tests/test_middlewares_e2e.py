"""Full crawls through the built-in middlewares, against the local HTTP server.

Each test starts real crawls: every one of them waits for the engine's idle
heartbeat, so the file takes a while. The browser tests skip themselves when
Playwright or its browser is not installed.
"""
import importlib.util
import os
import tempfile
import unittest
from urllib.parse import urlsplit

from aiofox.exceptions import HttpError
from aiofox.http import Request
from aiofox.spider import Spider

from test_crawl_e2e import _CrawlCase, playwright_available

# the installed HTTP handlers, to show the middlewares behave the same with each of them
INSTALLED_HANDLERS = [
    'aiofox.core.downloader.handlers.httpx.HttpxDownloadHandler',
    'aiofox.core.downloader.handlers.aiohttp.AioHttpDownloadHandler',
    'aiofox.core.downloader.handlers.requests.RequestsDownloadHandler',
]
def handler_id(handler):
    return handler.rsplit('.', 2)[-2]


# the handlers whose library tells, in the response, which redirects it went through
HANDLERS_KEEPING_HISTORY = INSTALLED_HANDLERS + ([
    'aiofox.core.downloader.handlers.curl_cffi.CurlCffiDownloadHandler']
    if importlib.util.find_spec('curl_cffi') is not None else [])


class _Recording(Spider):
    """Keeps the responses its callback receives."""

    name = 'mw_recording'
    custom_settings = {'SPIDER_IDLE': False}
    received = None

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.received = []

    async def parse(self, response):
        self.received.append(response)
        yield


# -- redirects ---------------------------------------------------------------


class PostRedirectSpider(_Recording):
    """POSTs a form to a redirecting URL and records what the final page saw."""

    name = 'mw_post_redirect'

    async def start_requests(self):
        yield Request(f'{self.start_urls[0]}/redirect?to=/echo', method='POST', body=b'a=1',
                      headers={'Content-Type': 'application/x-www-form-urlencoded'},
                      callback=self.parse)

    async def parse(self, response):
        headers = await response.json
        self.received.append((response, headers))
        yield


class TestRedirectsEndToEnd(_CrawlCase):

    async def test_a_chain_is_followed_by_the_engine_whatever_the_handler(self):
        for handler in INSTALLED_HANDLERS:
            with self.subTest(handler=handler_id(handler)):
                crawler, _ = await self.crawl(
                    _Recording, [f'{self.base}/redirect?to=/ok&times=3'],
                    DOWNLOAD_HANDLER=handler, REDIRECT_ENABLED=True, RETRY_ENABLED=False)
                final, = crawler.spider.received
                self.assertEqual((final.url, final.status), (f'{self.base}/ok', 200))
                # the engine walked the three redirects itself: the callback sees the whole chain
                redirect_urls = final.request.meta['redirect_urls']
                self.assertEqual(len(redirect_urls), 3)
                self.assertEqual(final.request.meta['redirect_times'], 3)
                # the redirect left its mark on the request it produced
                self.assertIn('redirected_302', final.request.flags)
                self.assertEqual(crawler.stats.get_value('redirect/count'), 3)

    async def test_without_the_middleware_the_http_library_follows_redirects(self):
        crawler, _ = await self.crawl(
            _Recording, [f'{self.base}/redirect?to=/ok&times=3'], RETRY_ENABLED=False)
        final, = crawler.spider.received
        self.assertEqual((final.url, final.status), (f'{self.base}/ok', 200))
        # nothing tells the callback a redirect happened: the library took the shortcut
        self.assertNotIn('redirect_urls', final.request.meta)

    async def test_a_post_becomes_a_get_through_a_redirect(self):
        for handler in INSTALLED_HANDLERS:
            with self.subTest(handler=handler_id(handler)):
                self.server.bodies.clear()
                crawler, _ = await self.crawl(
                    PostRedirectSpider, [self.base], DOWNLOAD_HANDLER=handler,
                    REDIRECT_ENABLED=True, RETRY_ENABLED=False)
                (final, headers), = crawler.spider.received
                self.assertEqual(final.url, f'{self.base}/echo')
                # the redirected request is a plain GET: no body, no header describing one
                self.assertNotIn('content-type', headers)
                self.assertNotIn('content-length', headers)
                self.assertEqual(self.server.bodies, [b'a=1'])

    async def test_a_redirect_loop_is_stopped(self):
        crawler, _ = await self.crawl(
            _Recording, [f'{self.base}/loop'], REDIRECT_ENABLED=True, REDIRECT_MAX_TIMES=3,
            RETRY_ENABLED=False)
        final, = crawler.spider.received
        self.assertEqual((urlsplit(final.url).path, final.status), ('/loop', 302))
        self.assertEqual(self.hits('/loop'), 4)  # the start request and three redirects
        self.assertEqual(crawler.stats.get_value('redirect/max_reached'), 1)


# -- cookies -----------------------------------------------------------------


class CookieSpider(Spider):
    """Fetches the page that sets cookies, then one that echoes the request headers."""

    name = 'mw_cookies'
    custom_settings = {'SPIDER_IDLE': False}
    cookie_header = None

    async def start_requests(self):
        yield Request(f'{self.start_urls[0]}/cookies/set', callback=self.cookies_set)

    async def cookies_set(self, response):
        # asked for once the cookies are stored, not in parallel with the request that sets them
        yield Request(f'{self.start_urls[0]}/echo', callback=self.echoed, cookies={'once': '1'})

    async def echoed(self, response):
        headers = await response.json
        self.cookie_header = headers.get('cookie')
        yield


class ThenEchoSpider(_Recording):
    """Fetches what it is given (a redirect the HTTP library follows itself), then /echo."""

    name = 'mw_then_echo'
    custom_settings = {'SPIDER_IDLE': False}

    async def start_requests(self):
        yield Request(self.start_urls[0], callback=self.redirected)

    async def redirected(self, response):
        parts = urlsplit(response.url)
        yield Request(f'{parts.scheme}://{parts.netloc}/echo', callback=self.parse)


class TestCookiesEndToEnd(_CrawlCase):

    async def test_cookies_are_sent_back_whatever_the_handler(self):
        for handler in INSTALLED_HANDLERS:
            with self.subTest(handler=handler_id(handler)):
                crawler, _ = await self.crawl(
                    CookieSpider, [self.base], DOWNLOAD_HANDLER=handler, COOKIES_ENABLED=True,
                    RETRY_ENABLED=False)
                header = crawler.spider.cookie_header
                for cookie in ('a=1', 'b=2', 'once=1'):  # set by the site, and given for this request
                    self.assertIn(cookie, header)

    async def test_cookies_are_off_by_default(self):
        crawler, _ = await self.crawl(CookieSpider, [self.base], RETRY_ENABLED=False)
        # only what the request itself carries is sent
        self.assertEqual(crawler.spider.cookie_header, 'once=1')

    async def test_the_cookie_a_redirect_sets_reaches_the_page_it_leads_to(self):
        # as after a login: every hop sets the session cookie again
        for handler in INSTALLED_HANDLERS:
            with self.subTest(handler=handler_id(handler)):
                crawler, _ = await self.crawl(
                    _Recording, [f'{self.base}/cookies/rotate?to=/echo&times=2'], DOWNLOAD_HANDLER=handler,
                    COOKIES_ENABLED=True, REDIRECT_ENABLED=True, RETRY_ENABLED=False)
                final, = crawler.spider.received
                self.assertEqual(final.url, f'{self.base}/echo')
                echoed = await final.json
                self.assertEqual(echoed.get('cookie'), f'sid={self.server.turns}')

    async def test_a_cookie_set_by_a_redirect_the_library_followed_is_kept(self):
        # the default: the redirect middleware is off and the HTTP library follows the redirect
        # itself. The cookie of the 302 on the way is kept for the requests that come after
        for handler in HANDLERS_KEEPING_HISTORY:
            with self.subTest(handler=handler_id(handler)):
                crawler, _ = await self.crawl(
                    ThenEchoSpider, [f'{self.base}/cookies/redirect?to=/echo'], DOWNLOAD_HANDLER=handler,
                    COOKIES_ENABLED=True, RETRY_ENABLED=False)
                echoed, = crawler.spider.received
                self.assertEqual(echoed.url, f'{self.base}/echo')
                self.assertIn('hop=1', (await echoed.json).get('cookie', ''))


# -- request headers ---------------------------------------------------------


class EchoSpider(Spider):
    """Asks two pages that echo the request headers."""

    name = 'mw_echo'
    custom_settings = {'SPIDER_IDLE': False}
    echoed = None

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.echoed = []

    async def start_requests(self):
        for n in (1, 2):
            yield Request(f'{self.start_urls[0]}/echo?n={n}', callback=self.parse)

    async def parse(self, response):
        self.echoed.append(await response.json)
        yield


class TestRequestHeadersEndToEnd(_CrawlCase):

    async def test_the_configured_headers_are_sent_and_rotated_per_domain(self):
        crawler, _ = await self.crawl(
            EchoSpider, [self.base], USER_AGENT='aiofox-test/1', RETRY_ENABLED=False,
            DEFAULT_HEADERS={'X-Test': '1', 'Accept-Language': ['en', 'zh']})
        first, second = crawler.spider.echoed
        for headers in (first, second):
            self.assertEqual(headers.get('user-agent'), 'aiofox-test/1')
            self.assertEqual(headers.get('x-test'), '1')
            self.assertIn(headers.get('accept-language'), ['en', 'zh'])
        # one pick for the whole domain
        self.assertEqual(first['accept-language'], second['accept-language'])


# -- status codes ------------------------------------------------------------


class StatusSpider(Spider):
    """Visits a page that exists and one that does not."""

    name = 'mw_status'
    custom_settings = {'SPIDER_IDLE': False}
    received = None
    failures = None

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.received = []
        self.failures = []

    async def start_requests(self):
        yield Request(f'{self.start_urls[0]}/ok', callback=self.parse)
        yield Request(f'{self.start_urls[0]}/missing', callback=self.parse, errback=self.errback)

    async def parse(self, response):
        self.received.append(response)
        yield

    async def errback(self, failure):
        self.failures.append(failure)
        yield


class TestHttpErrorEndToEnd(_CrawlCase):
    """Error status codes are dropped unless the spider asks for them."""

    async def test_an_error_status_is_dropped_and_reported_to_the_errback(self):
        crawler, _ = await self.crawl(
            StatusSpider, [self.base], HTTPERROR_ENABLED=True, RETRY_ENABLED=False)
        self.assertEqual([response.url for response in crawler.spider.received], [f'{self.base}/ok'])
        failure, = crawler.spider.failures
        self.assertIsInstance(failure, HttpError)
        self.assertEqual(failure.response.status, 404)
        self.assertEqual(crawler.stats.get_value('httperror/ignore/404'), 1)
        # it is a decision, not a failure of the spider
        self.assertNotIn('spider_exceptions/HttpError', crawler.stats.get_stats())

    async def test_without_the_middleware_the_callback_decides(self):
        crawler, _ = await self.crawl(StatusSpider, [self.base], RETRY_ENABLED=False)
        self.assertEqual(sorted(response.status for response in crawler.spider.received), [200, 404])
        self.assertEqual(crawler.spider.failures, [])


# -- HTTP cache --------------------------------------------------------------

CACHE_SETTINGS = {'HTTPCACHE_ENABLED': True}


class TestHttpCacheEndToEnd(_CrawlCase):

    def setUp(self):
        super().setUp()
        self.settings = dict(CACHE_SETTINGS, HTTPCACHE_DIR=os.path.join(tempfile.mkdtemp(), 'cache'))

    async def test_the_second_crawl_is_served_from_disk(self):
        first, _ = await self.crawl(
            _Recording, [f'{self.base}/ok', f'{self.base}/flaky'], **self.settings)
        # /flaky answered 503 twice before its 200
        self.assertEqual((self.hits('/ok'), self.hits('/flaky')), (1, 3))
        second, _ = await self.crawl(
            _Recording, [f'{self.base}/ok', f'{self.base}/flaky'], **self.settings)
        self.assertEqual((self.hits('/ok'), self.hits('/flaky')), (1, 3))  # nothing downloaded again
        self.assertEqual(second.stats.get_value('httpcache/hit'), 2)
        for response in second.spider.received:
            self.assertIn('cached', response.flags)
            self.assertIn('fresh', response.flags)
        # the error answers were not kept: only the final 200 of /flaky
        self.assertEqual(sorted(response.url.rsplit('/', 1)[-1] for response in second.spider.received),
                         ['flaky', 'ok'])
        self.assertEqual([response.status for response in second.spider.received], [200, 200])

    async def test_a_cached_page_reads_like_a_downloaded_one(self):
        await self.crawl(EchoSpider, [self.base], RETRY_ENABLED=False, **self.settings)
        crawler, _ = await self.crawl(EchoSpider, [self.base], RETRY_ENABLED=False, **self.settings)
        self.assertEqual(self.hits('/echo?n=1'), 1)
        # no HTTP library stands behind a cached response, JSON and text still work
        self.assertEqual(len(crawler.spider.echoed), 2)
        for headers in crawler.spider.echoed:
            self.assertIn('host', headers)
            self.assertIn('user-agent', headers)

    async def test_a_request_can_stay_out_of_the_cache(self):
        class Uncacheable(_Recording):
            name = 'mw_cache_uncacheable'

            async def start_requests(self):
                yield Request(f'{self.start_urls[0]}/ok', meta={'dont_cache': True})

        await self.crawl(Uncacheable, [self.base], **self.settings)
        await self.crawl(Uncacheable, [self.base], **self.settings)
        self.assertEqual(self.hits('/ok'), 2)


@unittest.skipUnless(playwright_available(), 'Playwright is not installed')
class TestBrowserCacheEndToEnd(_CrawlCase):

    async def test_a_rendered_page_is_cached_and_needs_no_browser_the_second_time(self):
        settings = dict(CACHE_SETTINGS, HTTPCACHE_DIR=os.path.join(tempfile.mkdtemp(), 'cache'))

        class RenderSpider(Spider):
            name = 'mw_render'
            custom_settings = {'SPIDER_IDLE': False}
            rendered = None

            def __init__(self, *args, **kwargs):
                super().__init__(*args, **kwargs)
                self.rendered = []

            async def start_requests(self):
                yield Request(self.start_urls[0], meta={'playwright': True}, dont_filter=True)

            async def parse(self, response):
                self.rendered.append((response.css('.rendered::text').get(), list(response.flags)))
                yield

        first, _ = await self.crawl(RenderSpider, [f'{self.base}/needs-js'], **settings)
        second, _ = await self.crawl(RenderSpider, [f'{self.base}/needs-js'], **settings)
        self.assertEqual(first.spider.rendered, [('js', ['playwright'])])
        # served from the cache: the rendered DOM again, and the page was not loaded again
        self.assertEqual(second.spider.rendered, [('js', ['playwright', 'cached', 'fresh'])])
        self.assertEqual(self.hits('/needs-js'), 1)


# -- automatic routing -------------------------------------------------------


@unittest.skipUnless(playwright_available(), 'Playwright is not installed')
class TestAutoRoutingEndToEnd(_CrawlCase):
    ROUTING = {'AUTO_BROWSER_ENABLED': True, 'RETRY_ENABLED': False}

    async def test_a_page_missing_the_markup_is_fetched_in_the_browser(self):
        crawler, _ = await self.crawl(
            _Recording, [f'{self.base}/needs-js'], AUTO_BROWSER_MISSING_SELECTORS=['.rendered'],
            **self.ROUTING)
        final, = crawler.spider.received
        # the plain HTTP answer of /needs-js has no ".rendered": it was fetched again in the browser
        self.assertEqual(final.css('.rendered::text').get(), 'js')
        self.assertIn('playwright', final.flags)
        self.assertEqual(final.request.meta['auto_routed'], 'missing_selectors')
        self.assertEqual(crawler.stats.get_value('hybrid/routed'), 1)
        self.assertEqual(self.hits('/needs-js'), 2)  # the HTTP attempt, then the browser

    async def test_a_url_pattern_sends_a_page_to_the_browser(self):
        crawler, _ = await self.crawl(
            _Recording, [f'{self.base}/spa', f'{self.base}/ok'],
            AUTO_BROWSER_URL_PATTERNS=[r'/spa$'], **self.ROUTING)
        by_url = {response.url: response for response in crawler.spider.received}
        self.assertEqual(by_url[f'{self.base}/spa'].css('#app::text').get(), 'js-rendered:none')
        self.assertIn('playwright', by_url[f'{self.base}/spa'].flags)
        self.assertNotIn('playwright', by_url[f'{self.base}/ok'].flags)
        self.assertEqual(crawler.stats.get_value('hybrid/routed'), 1)
        self.assertEqual(crawler.stats.get_value('hybrid/routed/url_pattern'), 1)

    async def test_the_spider_decides(self):
        class DecidingSpider(_Recording):
            name = 'mw_routing_spider'

            def needs_browser(self, response):
                return response.url.endswith('/needs-js')

        crawler, _ = await self.crawl(DecidingSpider, [f'{self.base}/needs-js'], **self.ROUTING)
        final, = crawler.spider.received
        self.assertEqual(final.css('.rendered::text').get(), 'js')
        self.assertEqual(final.request.meta['auto_routed'], 'spider')

    async def test_a_routed_page_is_served_from_the_cache_the_second_time(self):
        settings = dict(CACHE_SETTINGS, HTTPCACHE_DIR=os.path.join(tempfile.mkdtemp(), 'cache'),
                        AUTO_BROWSER_URL_PATTERNS=[r'/spa$'], **self.ROUTING)
        await self.crawl(_Recording, [f'{self.base}/spa'], **settings)
        self.assertEqual(self.hits('/spa'), 2)  # the HTTP attempt, then the browser
        crawler, _ = await self.crawl(_Recording, [f'{self.base}/spa'], **settings)
        final, = crawler.spider.received
        # the HTTP answer was not cached, the rendered one was: the plain HTTP
        # attempt is made again (one more hit), the routed request needs no browser
        self.assertEqual(final.css('#app::text').get(), 'js-rendered:none')
        self.assertIn('cached', final.flags)
        self.assertEqual(self.hits('/spa'), 3)


if __name__ == '__main__':
    unittest.main()

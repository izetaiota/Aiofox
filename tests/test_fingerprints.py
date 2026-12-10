"""The fingerprint settings: the scripts every browser context runs first
(``PLAYWRIGHT_INIT_SCRIPTS``) and the browser curl_cffi imitates
(``CURL_IMPERSONATE``)."""
import importlib.util
import os
import sys
import tempfile
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

from aiofox import exceptions
from aiofox.core.downloader.browser_pool import BrowserPool
from aiofox.http import Request
from aiofox.settings import Settings, default_settings
from aiofox.spider import Spider
from aiofox.utils.headers import has_header
from aiofox.utils.log import LogFormatter, logger

from test_crawl_e2e import _CrawlCase, playwright_available
from test_handler_connections import library_answer, make_handler
from test_playwright_pool import FakeContext, FakePlaywrightFactory, fake_playwright_module

SPIDER = SimpleNamespace(name='quotes')


def curl_handler():
    """The curl_cffi handler. An optional extra, so it is imported here and not at the top of
    the module: without the library the tests that need it skip themselves instead of the
    whole suite failing to import."""
    from aiofox.core.downloader.handlers.curl_cffi import CurlCffiDownloadHandler
    return CurlCffiDownloadHandler
HIDES_WEBDRIVER = 'Object.defineProperty(navigator, "webdriver", {get: () => undefined});'
MARKS_THE_PAGE = """document.addEventListener('DOMContentLoaded', () => {
    const mark = document.createElement('div');
    mark.id = 'injected';
    mark.textContent = 'aiofox';
    document.body.appendChild(mark);
});"""


def setUpModule():
    LogFormatter.get_logger(logger, settings=Settings({'LOG_LEVEL': 'CRITICAL'}))


class TestInitScripts(unittest.IsolatedAsyncioTestCase):
    """``PLAYWRIGHT_INIT_SCRIPTS`` goes to every new context, before the scripts of its pages."""

    async def asyncSetUp(self):
        patcher = patch.dict(sys.modules, fake_playwright_module(FakePlaywrightFactory()))
        patcher.start()
        self.addCleanup(patcher.stop)

    async def pool(self, scripts):
        pool = BrowserPool.from_settings(Settings({'PLAYWRIGHT_INIT_SCRIPTS': scripts}))
        self.addAsyncCleanup(pool.close)
        return pool

    async def test_every_context_runs_them_in_order(self):
        pool = await self.pool([HIDES_WEBDRIVER, MARKS_THE_PAGE])
        pooled = await pool.acquire()
        of_a_session = await pool.acquire('login')
        for context in (pooled, of_a_session):
            self.assertEqual(context.init_scripts, [HIDES_WEBDRIVER, MARKS_THE_PAGE])

    async def test_nothing_runs_unless_configured(self):
        pool = await self.pool([])
        context = await pool.acquire()
        self.assertEqual(context.init_scripts, [])

    async def test_an_entry_naming_a_file_is_read_from_it(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, 'stealth.js')
            with open(path, 'w', encoding='utf-8') as f:
                f.write(HIDES_WEBDRIVER)
            pool = await self.pool([path, MARKS_THE_PAGE])
            context = await pool.acquire()
        self.assertEqual(context.init_scripts, [HIDES_WEBDRIVER, MARKS_THE_PAGE])

    async def test_without_add_init_script_the_scripts_are_refused(self):
        pool = BrowserPool(init_scripts=[HIDES_WEBDRIVER])
        self.addAsyncCleanup(pool.close)
        with patch.object(FakeContext, 'add_init_script', None):
            with self.assertRaisesRegex(exceptions.NotConfigured, 'PLAYWRIGHT_INIT_SCRIPTS'):
                await pool.acquire()


class EchoSpider(Spider):
    """Fetches what it is given the way it is told to, and keeps what it got."""
    name = 'e2e_fingerprint'
    custom_settings = {'SPIDER_IDLE': False}

    def __init__(self, got, in_the_browser=False, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.got = got
        self.in_the_browser = in_the_browser

    async def start_requests(self):
        meta = {'playwright': True} if self.in_the_browser else {}
        for url in self.start_urls:
            yield Request(url, meta=meta)

    async def parse(self, response):
        self.got.append(response)


@unittest.skipUnless(playwright_available(), "Playwright is not installed (pip install aiofox[playwright])")
class TestInitScriptsWithBrowser(_CrawlCase):

    async def test_the_script_ran_before_the_page_was_read(self):
        got = []
        await self.crawl(EchoSpider, [f'{self.base}/ok'], spider_kwargs={'got': got, 'in_the_browser': True},
                         SPIDER_IDLE=False, PLAYWRIGHT_INIT_SCRIPTS=[MARKS_THE_PAGE])
        self.assertEqual(got[0].flags, ['playwright'])
        self.assertEqual(got[0].css('#injected::text').get(), 'aiofox')


@unittest.skipUnless(importlib.util.find_spec('curl_cffi') is not None, "curl_cffi is not installed")
class TestImpersonate(unittest.IsolatedAsyncioTestCase):
    """``CURL_IMPERSONATE`` and ``meta["impersonate"]``, as curl_cffi is asked for them."""

    def setUp(self):
        from aiofox.core.downloader.handlers import curl_cffi
        self.session = MagicMock()
        self.session.request = AsyncMock(side_effect=lambda *args, **kwargs: library_answer())
        patcher = patch.object(curl_cffi, 'AsyncSession', return_value=self.session)
        patcher.start()
        self.addCleanup(patcher.stop)

    async def download(self, handler, **meta):
        await handler.download_request(Request('http://example.com/', meta=meta), SPIDER)
        return self.session.request.call_args.kwargs

    async def test_nothing_is_imitated_unless_asked(self):
        self.assertNotIn('impersonate', await self.download(make_handler(curl_handler())))

    async def test_the_setting_names_the_browser(self):
        handler = make_handler(curl_handler(), CURL_IMPERSONATE='chrome124')
        self.assertEqual((await self.download(handler))['impersonate'], 'chrome124')

    async def test_a_list_of_browsers_one_is_picked_from(self):
        handler = make_handler(curl_handler(), CURL_IMPERSONATE=['chrome124', 'chrome131'])
        picked = {(await self.download(handler))['impersonate'] for _ in range(20)}
        self.assertEqual(picked, {'chrome124', 'chrome131'})

    async def test_a_request_chooses_its_own(self):
        handler = make_handler(curl_handler(), CURL_IMPERSONATE='chrome124')
        self.assertEqual((await self.download(handler, impersonate='safari15_5'))['impersonate'], 'safari15_5')
        self.assertNotIn('impersonate', await self.download(handler, impersonate=False))

    async def test_tls_ciphers_pick_one_at_random_as_before(self):
        handler = make_handler(curl_handler())
        for meta, settings in (({'TLS_CIPHERS': True}, {}), ({}, {'TLS_CIPHERS': True})):
            with self.subTest(meta=meta, settings=settings):
                handler = make_handler(curl_handler(), **settings)
                self.assertIn((await self.download(handler, **meta))['impersonate'], handler.browsers)


@unittest.skipUnless(importlib.util.find_spec('curl_cffi') is not None, "curl_cffi is not installed")
class TestTheUserAgentOfTheImitatedBrowser(unittest.IsolatedAsyncioTestCase):
    """A request that imitates a browser goes with the browser's own ``User-Agent`` and client
    hints: those of the request are left out, and curl_cffi sends the browser's for a request
    that carries none (what reaches a server is checked by ``TestImpersonateEndToEnd``)."""

    UA = 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0 Safari/537.36'
    HINTS = {'sec-ch-ua': '"Not_A Brand";v="8", "Chromium";v="120"', 'sec-ch-ua-mobile': '?0',
             'sec-ch-ua-platform': '"Windows"'}

    def setUp(self):
        from aiofox.core.downloader.handlers import curl_cffi
        self.session = MagicMock()
        self.session.request = AsyncMock(side_effect=lambda *args, **kwargs: library_answer())
        patcher = patch.object(curl_cffi, 'AsyncSession', return_value=self.session)
        patcher.start()
        self.addCleanup(patcher.stop)

    async def download(self, handler, headers=None, **meta):
        """Fetch a request with *headers* and *meta*: the headers curl_cffi was given, and the request."""
        request = Request('http://example.com/', headers=headers, meta=meta)
        await handler.download_request(request, SPIDER)
        sent = {name.lower(): value for name, value in self.session.request.call_args.kwargs['headers'].items()}
        return sent, request

    def test_it_is_on_unless_turned_off(self):
        self.assertTrue(default_settings.CURL_IMPERSONATE_USER_AGENT)

    async def test_the_user_agent_of_the_request_is_not_sent(self):
        handler = make_handler(curl_handler(), CURL_IMPERSONATE='chrome124')
        sent, request = await self.download(handler, {'User-Agent': self.UA})
        self.assertNotIn('user-agent', sent)
        self.assertNotIn('User-Agent', request.headers)
        self.assertEqual(self.session.request.call_args.kwargs['impersonate'], 'chrome124')

    async def test_the_client_hints_of_the_request_are_not_sent_either_and_nothing_else(self):
        handler = make_handler(curl_handler(), CURL_IMPERSONATE='safari15_5')
        headers = {**self.HINTS, 'Accept': 'text/html', 'Referer': 'http://example.com/', 'X-Custom': '1'}
        sent, _ = await self.download(handler, headers)
        self.assertEqual(sent, {'accept': 'text/html', 'referer': 'http://example.com/', 'x-custom': '1'})

    async def test_whatever_names_the_browser(self):
        for meta, settings in (({'impersonate': 'chrome124'}, {}), ({}, {'CURL_IMPERSONATE': 'chrome124'}),
                               ({'TLS_CIPHERS': True}, {}), ({}, {'TLS_CIPHERS': True})):
            with self.subTest(meta=meta, settings=settings):
                sent, _ = await self.download(make_handler(curl_handler(), **settings), {'User-Agent': self.UA}, **meta)
                self.assertNotIn('user-agent', sent)

    async def test_a_request_that_imitates_no_browser_keeps_its_headers(self):
        headers = {'User-Agent': self.UA, **self.HINTS}
        sent, _ = await self.download(make_handler(curl_handler()), headers)
        self.assertEqual(sent['user-agent'], self.UA)
        self.assertEqual(sent['sec-ch-ua'], self.HINTS['sec-ch-ua'])
        self.assertNotIn('impersonate', self.session.request.call_args.kwargs)
        # told not to imitate, where the setting says to
        handler = make_handler(curl_handler(), CURL_IMPERSONATE='chrome124')
        sent, _ = await self.download(handler, headers, impersonate=False)
        self.assertEqual(sent['user-agent'], self.UA)

    async def test_the_setting_off_keeps_the_headers_of_the_request(self):
        handler = make_handler(curl_handler(), CURL_IMPERSONATE='chrome124', CURL_IMPERSONATE_USER_AGENT=False)
        sent, request = await self.download(handler, {'User-Agent': self.UA, **self.HINTS})
        self.assertEqual(sent['user-agent'], self.UA)
        self.assertEqual(sent['sec-ch-ua'], self.HINTS['sec-ch-ua'])
        self.assertEqual(request.headers['User-Agent'], self.UA)

    async def test_a_request_decides_for_itself(self):
        keeps = make_handler(curl_handler(), CURL_IMPERSONATE='chrome124')
        sent, _ = await self.download(keeps, {'User-Agent': self.UA}, impersonate_user_agent=False)
        self.assertEqual(sent['user-agent'], self.UA)
        links = make_handler(curl_handler(), CURL_IMPERSONATE='chrome124', CURL_IMPERSONATE_USER_AGENT=False)
        sent, _ = await self.download(links, {'User-Agent': self.UA}, impersonate_user_agent=True)
        self.assertNotIn('user-agent', sent)

    async def test_also_when_the_headers_are_a_headers_object(self):
        from anti_header import Headers
        request = Request('http://example.com/', headers=Headers({'User-Agent': self.UA, 'Sec-Ch-Ua': '"Chromium";v="120"',
                                                                   'Accept': 'text/html'}),
                          meta={'impersonate': 'chrome124'})
        await make_handler(curl_handler()).download_request(request, SPIDER)
        sent = self.session.request.call_args.kwargs['headers']
        self.assertEqual(sent, {'accept': 'text/html'})
        self.assertFalse(has_header(request.headers, 'User-Agent'))

    async def test_a_user_agent_left_out_is_said_in_the_log(self):
        handler = make_handler(curl_handler(), CURL_IMPERSONATE='chrome124')
        await self.download(handler, {'User-Agent': self.UA})
        said = handler.logger.debug.call_args.args[0]
        self.assertIn('chrome124', said)
        self.assertIn("meta['impersonate_user_agent'] = False", said)
        handler.logger.debug.reset_mock()
        # nothing to tell where the request had no user agent of its own
        await self.download(handler)
        handler.logger.debug.assert_not_called()


class OwnUserAgentSpider(EchoSpider):
    """Fetches with a user agent of its own under the TLS fingerprint of a browser it names."""
    name = 'e2e_fingerprint_own_ua'
    UA = 'ExampleBot/1.0 (+https://example.com/bot)'

    async def start_requests(self):
        for url in self.start_urls:
            yield Request(url, headers={'User-Agent': self.UA},
                          meta={'impersonate': 'chrome124', 'impersonate_user_agent': False})


@unittest.skipUnless(importlib.util.find_spec('curl_cffi') is not None, "curl_cffi is not installed")
class TestImpersonateEndToEnd(_CrawlCase):

    CURL = 'aiofox.core.downloader.handlers.curl_cffi.CurlCffiDownloadHandler'
    CHROME_124 = 'Chrome/124.0.0.0 Safari/537.36'
    SAFARI_15_5 = 'Version/15.5 Safari/605.1.15'

    @staticmethod
    async def echoed(response):
        """The headers the test site got with *response*'s request."""
        return {name.lower(): value for name, value in (await response.json).items()}

    async def test_the_request_looks_like_the_browser(self):
        got = []
        await self.crawl(EchoSpider, [f'{self.base}/echo'], spider_kwargs={'got': got}, SPIDER_IDLE=False,
                         DOWNLOAD_HANDLER=self.CURL, CURL_IMPERSONATE='chrome124')
        headers = await self.echoed(got[0])
        self.assertIn(self.CHROME_124, headers['user-agent'])
        self.assertIn('Chromium', headers['sec-ch-ua'])

    async def test_the_user_agent_of_the_setting_gives_way_to_the_browser(self):
        # it used to go out under the TLS fingerprint and the client hints of another browser
        got = []
        await self.crawl(EchoSpider, [f'{self.base}/echo'], spider_kwargs={'got': got}, SPIDER_IDLE=False,
                         DOWNLOAD_HANDLER=self.CURL, CURL_IMPERSONATE='chrome124', USER_AGENT='aiofox/0.3.0')
        headers = await self.echoed(got[0])
        self.assertIn(self.CHROME_124, headers['user-agent'])
        self.assertIn('Chromium', headers['sec-ch-ua'])

    async def test_whichever_browser_is_picked_the_headers_are_its_own(self):
        got = []
        await self.crawl(EchoSpider, [f'{self.base}/echo?n={n}' for n in range(20)], spider_kwargs={'got': got},
                         SPIDER_IDLE=False, DOWNLOAD_HANDLER=self.CURL,
                         CURL_IMPERSONATE=['chrome124', 'safari15_5'], USER_AGENT='aiofox/0.3.0')
        families = set()
        for response in got:
            headers = await self.echoed(response)
            self.assertNotEqual(headers['user-agent'], 'aiofox/0.3.0')
            if self.CHROME_124 in headers['user-agent']:
                self.assertIn('Chromium', headers['sec-ch-ua'])
                families.add('chrome')
            else:
                self.assertIn(self.SAFARI_15_5, headers['user-agent'])
                self.assertNotIn('sec-ch-ua', headers)  # Safari sends no client hints
                families.add('safari')
        self.assertEqual(families, {'chrome', 'safari'})

    async def test_turned_off_the_user_agent_of_the_setting_goes(self):
        got = []
        await self.crawl(EchoSpider, [f'{self.base}/echo'], spider_kwargs={'got': got}, SPIDER_IDLE=False,
                         DOWNLOAD_HANDLER=self.CURL, CURL_IMPERSONATE='chrome124', USER_AGENT='aiofox/0.3.0',
                         CURL_IMPERSONATE_USER_AGENT=False)
        headers = await self.echoed(got[0])
        self.assertEqual(headers['user-agent'], 'aiofox/0.3.0')
        # the browser's client hints go with it all the same: the mismatch the setting spares
        self.assertIn('Chromium', headers['sec-ch-ua'])

    async def test_a_request_keeps_its_own_user_agent(self):
        got = []
        await self.crawl(OwnUserAgentSpider, [f'{self.base}/echo'], spider_kwargs={'got': got}, SPIDER_IDLE=False,
                         DOWNLOAD_HANDLER=self.CURL, CURL_IMPERSONATE='chrome131')
        headers = await self.echoed(got[0])
        self.assertEqual(headers['user-agent'], OwnUserAgentSpider.UA)


if __name__ == '__main__':
    unittest.main()

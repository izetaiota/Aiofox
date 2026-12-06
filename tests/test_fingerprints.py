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
from aiofox.settings import Settings
from aiofox.spider import Spider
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
class TestImpersonateEndToEnd(_CrawlCase):

    async def test_the_request_looks_like_the_browser(self):
        got = []
        await self.crawl(EchoSpider, [f'{self.base}/echo'], spider_kwargs={'got': got}, SPIDER_IDLE=False,
                         DOWNLOAD_HANDLER='aiofox.core.downloader.handlers.curl_cffi.CurlCffiDownloadHandler',
                         CURL_IMPERSONATE='chrome124')
        headers = {name.lower(): value for name, value in (await got[0].json).items()}
        self.assertIn('Chrome/124', headers['user-agent'])
        self.assertIn('Chromium', headers['sec-ch-ua'])


if __name__ == '__main__':
    unittest.main()

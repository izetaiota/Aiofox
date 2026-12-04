"""Unit tests for the Playwright browser context pool and download handler.

Playwright is replaced by fakes that follow its async API, so these tests run
without the package or a browser installed."""
import asyncio
import hashlib
import os
import sys
import tempfile
import time
import types
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import aiofox.exceptions as aiofox_exceptions
from aiofox.core.downloader.browser_pool import BrowserPool
from aiofox.core.downloader.handlers.playwright import PlaywrightDownloadHandler
from aiofox.http import Request
from aiofox.http.response.text import TextResponse
from aiofox.settings import Settings


class FakeError(Exception):
    """Stand-in for playwright.async_api.Error."""


PNG = b'\x89PNG\r\n\x1a\n' + bytes(16)  # the PNG magic number, and nothing else


class FakeRoute:
    def __init__(self, resource_type):
        self.request = SimpleNamespace(resource_type=resource_type)
        self.abort = AsyncMock()
        self.continue_ = AsyncMock()


class FakeResponse:
    status = 200

    async def headers_array(self):
        return [
            {'name': 'Content-Type', 'value': 'text/html; charset=utf-8'},
            {'name': 'Set-Cookie', 'value': 'a=1'},
            {'name': 'Set-Cookie', 'value': 'b=2'},
        ]


class FakePage:
    def __init__(self, context):
        self.context = context
        self.url = 'about:blank'
        self.routes = []
        self.goto_kwargs = None
        self.waited_for = None
        self.closed = False
        self.actions = []  # what was done in the page once it loaded, in order
        self.value = None  # what a fill() left in the input, as content() shows it
        self.keyboard = SimpleNamespace(press=self._press)
        self.mouse = SimpleNamespace(wheel=self._wheel)

    async def route(self, pattern, handler):
        self.routes.append((pattern, handler))

    async def goto(self, url, wait_until=None, timeout=None):
        self.goto_kwargs = {'wait_until': wait_until, 'timeout': timeout}
        browser = self.context.browser
        browser.goto_calls += 1
        if browser.errors:
            error = browser.errors.pop(0)
            if getattr(error, 'crashes', False):
                browser.crash()
            raise error
        self.url = url
        return FakeResponse()

    async def wait_for_selector(self, selector, timeout=None):
        self.waited_for = (selector, timeout)
        self.actions.append(('wait_for', selector, timeout))
        error = self.context.browser.wait_error
        if error is not None:
            self.context.browser.wait_error = None
            raise error

    async def click(self, selector, timeout=None):
        self.actions.append(('click', selector, timeout))
        self._raise_action_error('click')

    async def fill(self, selector, value, timeout=None):
        self.actions.append(('fill', selector, value, timeout))
        self.value = value
        self._raise_action_error('fill')

    async def _press(self, key):
        self.actions.append(('press', key))

    async def _wheel(self, delta_x, delta_y):
        self.actions.append(('scroll', delta_x, delta_y))

    async def wait_for_timeout(self, timeout):
        self.actions.append(('wait', timeout))
        await asyncio.sleep(timeout / 1000)  # a real wait spends the page timeout

    async def evaluate(self, expression, arg=None):
        return None  # the page scripts (waiting for a scroll to settle, ...)

    async def screenshot(self, **kwargs):
        self.actions.append(('screenshot', kwargs))
        if 'path' in kwargs:
            # like Playwright: the file is written, and the image is returned all the same
            with open(kwargs['path'], 'wb') as f:
                f.write(PNG)
        return PNG

    def _raise_action_error(self, step):
        error = self.context.browser.action_error
        if error is not None and error.step == step:
            self.context.browser.action_error = None
            raise error

    async def content(self):
        if self.value is not None:
            return f'<html><body><h1>{self.url}</h1><input value="{self.value}"></body></html>'
        return f'<html><body><h1>{self.url}</h1></body></html>'

    async def close(self):
        self.closed = True


class FakeContext:
    def __init__(self, browser, kwargs=None):
        self.browser = browser
        self.kwargs = kwargs or {}  # the Browser.new_context() arguments
        self.pages = []
        self.closed = False
        self.cookie_batches = []  # the lists add_cookies() was given
        self.init_scripts = []  # the scripts add_init_script() was given

    async def new_page(self):
        page = FakePage(self)
        self.pages.append(page)
        return page

    async def add_init_script(self, script=None, path=None):
        self.init_scripts.append(script if script is not None else path)

    async def cookies(self):
        return [{'name': 'sid', 'value': '1', 'domain': 'example.com'}]

    async def add_cookies(self, cookies):
        self.cookie_batches.append(cookies)

    async def close(self):
        self.closed = True


class FakeBrowser:
    """Stand-in for playwright's Browser.

    ``errors`` is the queue of exceptions raised by the next ``goto()`` calls;
    an error with ``crashes = True`` takes the browser down with it.
    ``action_error`` is raised by the next page action whose step is
    ``action_error.step``.
    """

    def __init__(self):
        self.contexts = []
        self.handlers = {}
        self._connected = True
        self.errors = []
        self.wait_error = None
        self.action_error = None
        self.goto_calls = 0
        self.launch_kwargs = None

    def on(self, event, callback):
        self.handlers[event] = callback

    def is_connected(self):
        return self._connected

    async def new_context(self, **kwargs):
        context = FakeContext(self, kwargs)
        self.contexts.append(context)
        return context

    async def close(self):
        self._connected = False

    def crash(self):
        self._connected = False
        self.handlers.get('disconnected', lambda browser: None)(self)


class FakePlaywrightFactory:
    """What ``async_playwright().start()`` returns; counts launches.

    Each entry of ``errors_per_launch`` is the list of errors raised by the
    ``goto()`` calls of one launched browser (consumed in launch order).
    """

    def __init__(self):
        self.browsers = []
        self.drivers = []
        self.errors_per_launch = []

    def make(self):
        factory = self

        class _Launcher:
            async def launch(self, headless, args):
                browser = FakeBrowser()
                browser.launch_kwargs = {'headless': headless, 'args': args}
                if factory.errors_per_launch:
                    browser.errors.extend(factory.errors_per_launch.pop(0))
                factory.browsers.append(browser)
                return browser

        driver = SimpleNamespace(chromium=_Launcher(), stopped=False)

        async def stop():
            driver.stopped = True
        driver.stop = stop
        self.drivers.append(driver)
        return driver


def fake_playwright_module(factory):
    async def start():
        return factory.make()

    async_api = types.ModuleType('playwright.async_api')
    async_api.async_playwright = lambda: SimpleNamespace(start=start)
    async_api.Error = FakeError
    package = types.ModuleType('playwright')
    package.async_api = async_api
    return {'playwright': package, 'playwright.async_api': async_api}


class TestBrowserPool(unittest.IsolatedAsyncioTestCase):

    async def asyncSetUp(self):
        self.factory = FakePlaywrightFactory()
        patcher = patch.dict(sys.modules, fake_playwright_module(self.factory))
        patcher.start()
        self.addCleanup(patcher.stop)
        self.pool = BrowserPool()
        self.addAsyncCleanup(self.pool.close)

    async def test_launches_once_and_reuses_a_context(self):
        await self.pool.start()
        await self.pool.start()
        self.assertEqual(len(self.factory.browsers), 1)
        self.assertTrue(self.pool.connected)
        self.assertEqual(self.factory.browsers[0].launch_kwargs,
                         {'headless': True, 'args': []})

        first = await self.pool.acquire()
        await self.pool.release(first)
        second = await self.pool.acquire()
        self.assertIs(first, second)
        self.assertEqual(len(self.factory.browsers[0].contexts), 1)

    async def test_max_contexts_bounds_the_pool(self):
        pool = BrowserPool(max_contexts=2)
        self.addAsyncCleanup(pool.close)
        first = await pool.acquire()
        second = await pool.acquire()
        self.assertIsNot(first, second)

        waiter = asyncio.create_task(pool.acquire())
        await asyncio.sleep(0.01)
        self.assertFalse(waiter.done())  # the pool is full

        await pool.release(first)
        self.assertIs(await asyncio.wait_for(waiter, 2), first)

    async def test_context_is_recycled_after_max_uses(self):
        pool = BrowserPool(context_max_uses=2)
        self.addAsyncCleanup(pool.close)
        context = await pool.acquire()
        await pool.release(context)
        self.assertFalse(context.closed)
        again = await pool.acquire()
        await pool.release(again)
        # it served two pages: it is closed instead of being pooled again
        self.assertTrue(context.closed)
        self.assertEqual(pool.stats()['pooled'], 0)
        fresh = await pool.acquire()
        self.assertIsNot(fresh, context)
        self.assertEqual(len(self.factory.browsers[0].contexts), 2)

    async def test_idle_context_is_reaped(self):
        pool = BrowserPool(context_idle_timeout=0)
        self.addAsyncCleanup(pool.close)
        context = await pool.acquire()
        await pool.release(context)
        self.assertEqual(pool.stats()['idle'], 1)
        self.assertEqual(await pool.reap_idle(), 1)
        self.assertTrue(context.closed)
        self.assertEqual(pool.stats(),
                         {'connected': True, 'pooled': 0, 'idle': 0, 'one_off': 0, 'sessions': 0})

    async def test_recently_used_context_is_not_reaped(self):
        pool = BrowserPool(context_idle_timeout=60)
        self.addAsyncCleanup(pool.close)
        context = await pool.acquire()
        await pool.release(context)
        self.assertEqual(await pool.reap_idle(), 0)
        self.assertFalse(context.closed)

    async def test_session_contexts_are_dedicated_and_kept(self):
        s1 = await self.pool.acquire('login')
        self.assertIs(await self.pool.acquire('login'), s1)
        s2 = await self.pool.acquire('other')
        self.assertIsNot(s1, s2)

        # releasing a session context keeps it: recycling it would drop the session
        await self.pool.release(s1, 'login')
        self.assertEqual(self.pool.stats()['sessions'], 2)
        self.assertEqual(self.pool.stats()['idle'], 0)

        await self.pool.close()
        self.assertTrue(s1.closed and s2.closed)
        self.assertTrue(self.factory.drivers[0].stopped)
        self.assertFalse(self.pool.connected)

    async def test_crash_clears_the_pool_and_the_next_acquire_relaunches(self):
        context = await self.pool.acquire()
        await self.pool.release(context)
        browser = self.factory.browsers[0]
        browser.crash()

        self.assertFalse(self.pool.connected)
        self.assertEqual(self.pool.stats()['pooled'], 0)
        await asyncio.sleep(0)  # let the disconnect notification run

        fresh = await self.pool.acquire()
        self.assertEqual(len(self.factory.browsers), 2)
        self.assertIn(fresh, [c for b in self.factory.browsers for c in b.contexts])
        self.assertIsNot(fresh, context)

    async def test_waiter_wakes_up_when_the_browser_crashes(self):
        pool = BrowserPool(max_contexts=1)
        self.addAsyncCleanup(pool.close)
        held = await pool.acquire()
        waiter = asyncio.create_task(pool.acquire())
        await asyncio.sleep(0.01)
        self.assertFalse(waiter.done())

        self.factory.browsers[0].crash()
        # without a wake-up the waiter would block forever: nobody can release
        replacement = await asyncio.wait_for(waiter, 2)
        self.assertIsNot(replacement, held)

    async def test_missing_playwright_raises_not_configured(self):
        with patch.dict(sys.modules, {'playwright.async_api': None}):
            pool = BrowserPool()
            with self.assertRaises(aiofox_exceptions.NotConfigured) as caught:
                await pool.start()
        self.assertIn('playwright install', str(caught.exception))

    async def test_missing_browser_binary_raises_not_configured(self):
        async def failing_launch(headless, args):
            raise FakeError('BrowserType.launch: Executable doesn\'t exist at '
                            'C:\\ms-playwright\\chromium-1255\\chrome.exe')

        driver = SimpleNamespace(chromium=SimpleNamespace(launch=failing_launch), stopped=False)

        async def stop():
            driver.stopped = True
        driver.stop = stop

        with patch.dict(sys.modules, fake_playwright_module(SimpleNamespace(make=lambda: driver))):
            pool = BrowserPool()
            with self.assertRaises(aiofox_exceptions.NotConfigured) as caught:
                await pool.start()
        self.assertIn('playwright install', str(caught.exception))
        self.assertTrue(driver.stopped)  # the driver is not left running
        self.assertFalse(pool.connected)

    async def test_from_settings_reads_the_playwright_settings(self):
        pool = BrowserPool.from_settings(Settings({
            'PLAYWRIGHT_BROWSER_TYPE': 'firefox',
            'PLAYWRIGHT_HEADLESS': False,
            'PLAYWRIGHT_LAUNCH_ARGS': ['--no-sandbox'],
            'PLAYWRIGHT_MAX_CONTEXTS': 3,
            'PLAYWRIGHT_CONTEXT_MAX_USES': 9,
            'PLAYWRIGHT_CONTEXT_IDLE_TIMEOUT': 5,
        }))
        self.assertEqual((pool.browser_type, pool.headless, pool.launch_args),
                         ('firefox', False, ['--no-sandbox']))
        self.assertEqual((pool.max_contexts, pool.context_max_uses, pool.context_idle_timeout),
                         (3, 9, 5.0))
        self.assertEqual(pool.context_kwargs, {})

    async def test_acquire_after_close_fails(self):
        await self.pool.close()
        with self.assertRaises(RuntimeError):
            await self.pool.acquire()

    async def test_context_kwargs_reach_every_new_context(self):
        pool = BrowserPool(context_kwargs={'user_agent': 'aiofox', 'viewport': {'width': 1, 'height': 2}})
        self.addAsyncCleanup(pool.close)
        pooled = await pool.acquire()
        self.assertEqual(pooled.kwargs, {'user_agent': 'aiofox', 'viewport': {'width': 1, 'height': 2}})

        # a session keeps the arguments of the request that created it, later ones are ignored
        await pool.acquire('login', {'proxy': {'server': 'http://a:1'}})
        await pool.acquire('login', {'proxy': {'server': 'http://b:2'}})
        self.assertEqual(len(self.factory.browsers[0].contexts), 2)
        self.assertEqual(self.factory.browsers[0].contexts[1].kwargs, {
            'user_agent': 'aiofox', 'viewport': {'width': 1, 'height': 2}, 'proxy': {'server': 'http://a:1'}})
        self.assertEqual(pool.context_options('login'), {'proxy': {'server': 'http://a:1'}})
        self.assertIsNone(pool.context_options('other'))
        await pool.release(pooled)

    async def test_a_one_off_context_is_closed_once_released(self):
        pooled = await self.pool.acquire()
        own = await self.pool.acquire(context_kwargs={'proxy': {'server': 'http://a:1'}}, one_off=True)
        self.assertIsNot(own, pooled)
        self.assertEqual(own.kwargs, {'proxy': {'server': 'http://a:1'}})
        self.assertEqual(self.pool.stats(),
                         {'connected': True, 'pooled': 2, 'idle': 0, 'one_off': 1, 'sessions': 0})

        await self.pool.release(own)
        # nothing of it may reach the next request: it is closed, not pooled
        self.assertTrue(own.closed)
        self.assertEqual(self.pool.stats()['pooled'], 1)
        await self.pool.release(pooled)
        self.assertIs(await self.pool.acquire(), pooled)
        self.assertFalse(pooled.closed)

    async def test_a_one_off_context_counts_against_max_contexts(self):
        pool = BrowserPool(max_contexts=1)
        self.addAsyncCleanup(pool.close)
        pooled = await pool.acquire()
        waiter = asyncio.create_task(pool.acquire(context_kwargs={'proxy': {'server': 'http://a:1'}},
                                                   one_off=True))
        await asyncio.sleep(0.01)
        self.assertFalse(waiter.done())  # the limit is reached, it waits for a context in use

        await pool.release(pooled)
        # the pooled context is idle by then: it gives way instead of staying unused
        own = await asyncio.wait_for(waiter, 2)
        self.assertIsNot(own, pooled)
        self.assertTrue(pooled.closed)
        await pool.release(own)
        self.assertTrue(own.closed)
        self.assertEqual(pool.stats()['pooled'], 0)

    async def test_session_options_are_forgotten_with_the_browser(self):
        await self.pool.acquire('login', {'proxy': {'server': 'http://a:1'}})
        self.factory.browsers[0].crash()
        await asyncio.sleep(0)
        self.assertIsNone(self.pool.context_options('login'))
        # the session context is created again, by the next request and with its arguments
        await self.pool.acquire('login', {'proxy': {'server': 'http://b:2'}})
        self.assertEqual(self.pool.context_options('login'), {'proxy': {'server': 'http://b:2'}})

    async def test_from_settings_reads_the_fingerprint_settings(self):
        pool = BrowserPool.from_settings(Settings({
            'PLAYWRIGHT_USER_AGENT': 'aiofox/1.0',
            'PLAYWRIGHT_VIEWPORT': {'width': 321, 'height': 234},
            'PLAYWRIGHT_LOCALE': 'fr-FR',
            'PLAYWRIGHT_TIMEZONE_ID': 'Asia/Tokyo',
            'PLAYWRIGHT_EXTRA_CONTEXT_ARGS': '{"device_scale_factor": 2}',
        }))
        self.assertEqual(pool.context_kwargs, {
            'user_agent': 'aiofox/1.0',
            'locale': 'fr-FR',
            'timezone_id': 'Asia/Tokyo',
            'viewport': {'width': 321, 'height': 234},
            'device_scale_factor': 2,
        })
        # by default every fingerprint option is left to Playwright
        self.assertEqual(BrowserPool.from_settings(Settings()).context_kwargs, {})


def make_handler(pool, **settings):
    handler = PlaywrightDownloadHandler(Settings(settings), SimpleNamespace(), pool=pool)
    handler.logger = MagicMock()
    handler.di = SimpleNamespace(
        get=lambda key: TextResponse if key == 'response' else aiofox_exceptions)
    return handler


class TestPlaywrightDownloadHandler(unittest.IsolatedAsyncioTestCase):

    async def asyncSetUp(self):
        self.factory = FakePlaywrightFactory()
        patcher = patch.dict(sys.modules, fake_playwright_module(self.factory))
        patcher.start()
        self.addCleanup(patcher.stop)
        self.pool = BrowserPool()
        self.addAsyncCleanup(self.pool.close)
        self.handler = make_handler(self.pool)
        self.spider = SimpleNamespace(name='browser')

    @property
    def browser(self):
        return self.factory.browsers[0]

    def page_request(self, path='/page', **meta):
        meta.setdefault('playwright', True)
        return Request('http://example.com' + path, meta=meta)

    async def test_renders_the_page_into_a_text_response(self):
        response = await self.handler.download_request(self.page_request(), self.spider)
        self.assertIsInstance(response, TextResponse)
        self.assertEqual(response.status, 200)
        self.assertEqual(response.url, 'http://example.com/page')
        self.assertEqual(response.css('h1::text').get(), 'http://example.com/page')
        self.assertEqual(response.flags, ['playwright'])
        self.assertEqual(response.cookies, {'sid': '1'})
        self.assertEqual(response.headers[b'Content-Type'], b'text/html; charset=utf-8')
        # repeated headers are joined instead of overwritten
        self.assertEqual(response.headers[b'Set-Cookie'], b'a=1, b=2')

        page = self.browser.contexts[0].pages[0]
        self.assertEqual(page.goto_kwargs, {'wait_until': 'load', 'timeout': 30000})
        self.assertTrue(page.closed)
        # the context goes back to the pool for the next request
        self.assertEqual(self.pool.stats()['idle'], 1)

    async def test_default_resource_blocking(self):
        await self.handler.download_request(self.page_request(), self.spider)
        page = self.browser.contexts[0].pages[0]
        self.assertEqual([pattern for pattern, _ in page.routes], ['**/*'])
        route_handler = page.routes[0][1]

        image, document, font = FakeRoute('image'), FakeRoute('document'), FakeRoute('font')
        await route_handler(image)
        await route_handler(document)
        await route_handler(font)
        image.abort.assert_awaited_once()
        image.continue_.assert_not_awaited()
        document.continue_.assert_awaited_once()
        document.abort.assert_not_awaited()
        font.abort.assert_awaited_once()

    async def test_resource_blocking_overrides(self):
        await self.handler.download_request(
            self.page_request(playwright_block_resources=False), self.spider)
        self.assertEqual(self.browser.contexts[0].pages[0].routes, [])

        await self.handler.download_request(
            self.page_request(playwright_block_resources=['media']), self.spider)
        # the first request released its context, the second one reuses it with a new page
        page = self.browser.contexts[0].pages[1]
        route_handler = page.routes[0][1]
        media, image = FakeRoute('media'), FakeRoute('image')
        await route_handler(media)
        await route_handler(image)
        media.abort.assert_awaited_once()
        image.continue_.assert_awaited_once()

        self.assertEqual(self.handler.blocked_resources(
            self.page_request(playwright_block_resources=True)),
            frozenset({'image', 'media', 'font'}))
        self.assertEqual(self.handler.blocked_resources(
            self.page_request(playwright_block_resources=[])), frozenset())

    async def test_session_id_binds_a_dedicated_context(self):
        first = await self.handler.download_request(
            self.page_request('/1', session_id='login'), self.spider)
        self.assertEqual(first.status, 200)
        await self.handler.download_request(self.page_request('/2', session_id='login'), self.spider)
        self.assertEqual(len(self.browser.contexts), 1)
        self.assertEqual(len(self.browser.contexts[0].pages), 2)

        await self.handler.download_request(self.page_request('/3', session_id='guest'), self.spider)
        self.assertEqual(len(self.browser.contexts), 2)

        # anonymous requests do not share a context with a session
        await self.handler.download_request(self.page_request('/4'), self.spider)
        self.assertEqual(len(self.browser.contexts), 3)

    async def test_anonymous_requests_reuse_a_pooled_context(self):
        await self.handler.download_request(self.page_request('/1'), self.spider)
        await self.handler.download_request(self.page_request('/2'), self.spider)
        self.assertEqual(len(self.browser.contexts), 1)
        self.assertEqual(len(self.browser.contexts[0].pages), 2)

    async def test_non_get_requests_are_rejected(self):
        request = Request('http://example.com/page', method='POST', body=b'a=1',
                          meta={'playwright': True})
        with self.assertRaises(aiofox_exceptions.NotSupported):
            await self.handler.download_request(request, self.spider)
        self.assertEqual(self.factory.browsers, [])  # no browser was even launched

    async def test_timeout_is_reported_and_the_context_discarded(self):
        self.factory.errors_per_launch.append([FakeError('Page.goto: Timeout 30000ms exceeded.')])

        with self.assertRaises(aiofox_exceptions.TimeoutError):
            await self.handler.download_request(self.page_request(), self.spider)
        # a page that timed out leaves a possibly busy context behind: it is not reused
        self.assertEqual(self.pool.stats()['pooled'], 0)
        self.assertTrue(self.browser.contexts[0].closed)

    async def test_network_failures_are_reported_as_connection_errors(self):
        self.factory.errors_per_launch.append(
            [FakeError('Page.goto: net::ERR_CONNECTION_REFUSED at http://example.com/page')])
        with self.assertRaises(aiofox_exceptions.ConnectionError):
            await self.handler.download_request(self.page_request(), self.spider)

    async def test_other_page_errors_are_download_errors(self):
        self.factory.errors_per_launch.append(
            [FakeError('Page.goto: net::ERR_INVALID_ARGUMENT at http://example.com/page')])
        with self.assertRaises(aiofox_exceptions.DownloadError) as caught:
            await self.handler.download_request(self.page_request(), self.spider)
        self.assertNotIsInstance(caught.exception, aiofox_exceptions.TimeoutError)
        self.assertNotIsInstance(caught.exception, aiofox_exceptions.ConnectionError)

    async def test_browser_crash_restarts_and_retries_once(self):
        crash = FakeError('Target page, context or browser has been closed')
        crash.crashes = True
        self.factory.errors_per_launch.append([crash])

        response = await self.handler.download_request(self.page_request(), self.spider)
        self.assertEqual(response.status, 200)
        self.assertEqual(len(self.factory.browsers), 2)  # relaunched once
        self.handler.logger.warning.assert_called_once()

    async def test_second_crash_gives_up(self):
        first, second = FakeError('closed'), FakeError('closed again')
        first.crashes = second.crashes = True
        self.factory.errors_per_launch.extend([[first], [second]])

        with self.assertRaises(aiofox_exceptions.DownloadError):
            await self.handler.download_request(self.page_request(), self.spider)
        self.assertEqual(len(self.factory.browsers), 2)

    async def test_wait_until_comes_from_the_setting_or_the_request(self):
        await self.handler.download_request(self.page_request(), self.spider)
        self.assertEqual(self.browser.contexts[0].pages[0].goto_kwargs['wait_until'], 'load')

        handler = make_handler(self.pool, PLAYWRIGHT_WAIT_UNTIL='networkidle')
        await handler.download_request(self.page_request(), self.spider)
        self.assertEqual(self.browser.contexts[0].pages[1].goto_kwargs['wait_until'],
                         'networkidle')
        await handler.download_request(
            self.page_request(playwright_wait_until='domcontentloaded'), self.spider)
        self.assertEqual(self.browser.contexts[0].pages[2].goto_kwargs['wait_until'],
                         'domcontentloaded')

    async def test_wait_for_selector_shares_the_page_timeout(self):
        await self.handler.download_request(
            self.page_request(playwright_wait_for='#app span'), self.spider)
        page = self.browser.contexts[0].pages[0]
        selector, timeout = page.waited_for
        self.assertEqual(selector, '#app span')
        # whatever is left of PLAYWRIGHT_PAGE_TIMEOUT after the navigation
        self.assertTrue(0 < timeout <= 30000)
        self.assertTrue(page.closed)

    async def test_wait_for_selector_timeout_is_a_timeout_error(self):
        await self.handler.download_request(self.page_request(), self.spider)  # launches the browser
        self.browser.wait_error = FakeError('wait_for_selector: Timeout 12000ms exceeded.')
        with self.assertRaises(aiofox_exceptions.TimeoutError):
            await self.handler.download_request(
                self.page_request(playwright_wait_for='#app span'), self.spider)

    async def test_session_survives_a_page_timeout(self):
        self.factory.errors_per_launch.append([FakeError('Page.goto: Timeout 30000ms exceeded.')])
        with self.assertRaises(aiofox_exceptions.TimeoutError):
            await self.handler.download_request(self.page_request('/1', session_id='login'),
                                                self.spider)
        # a timed-out page must not log the session out: its context is kept
        context = self.browser.contexts[0]
        self.assertFalse(context.closed)
        self.assertEqual(self.pool.stats()['sessions'], 1)

        await self.handler.download_request(self.page_request('/2', session_id='login'),
                                            self.spider)
        self.assertEqual(len(self.browser.contexts), 1)
        self.assertEqual(len(context.pages), 2)
        self.assertTrue(context.pages[0].closed)

    async def test_closed_session_context_is_dropped(self):
        self.factory.errors_per_launch.append(
            [FakeError('Target page, context or browser has been closed')])
        with self.assertRaises(aiofox_exceptions.DownloadError):
            await self.handler.download_request(self.page_request(session_id='login'), self.spider)
        # the browser is alive, but this context cannot serve another page
        self.assertTrue(self.browser.contexts[0].closed)
        self.assertEqual(self.pool.stats()['sessions'], 0)
        self.assertEqual(len(self.factory.browsers), 1)

    async def test_missing_playwright_logs_a_clear_error(self):
        with patch.dict(sys.modules, {'playwright.async_api': None}):
            with self.assertRaises(aiofox_exceptions.NotConfigured):
                await self.handler.download_request(self.page_request(), self.spider)
        self.assertIn('Playwright', str(self.handler.logger.error.call_args.kwargs['hint']))

    # -- page actions --------------------------------------------------------

    async def test_page_actions_run_before_the_content_is_read(self):
        actions = [
            {'fill': ['#name', 'aiofox']},
            {'press': 'Enter'},
            {'scroll': 600},
            {'wait': 50},
            {'wait_for': '.result'},
        ]
        response = await self.handler.download_request(
            self.page_request(playwright_page_action=actions), self.spider)
        page = self.browser.contexts[0].pages[0]
        self.assertEqual([step[0] for step in page.actions], ['fill', 'press', 'scroll', 'wait', 'wait_for'])
        fill, press, scroll, wait, wait_for = page.actions
        self.assertEqual(fill[:3], ('fill', '#name', 'aiofox'))
        self.assertTrue(0 < fill[3] <= 30000)  # what is left of the page timeout
        self.assertEqual([press, scroll, wait], [('press', 'Enter'), ('scroll', 0, 600), ('wait', 50)])
        self.assertEqual(wait_for[:2], ('wait_for', '.result'))
        # the response shows the page as the actions left it
        self.assertEqual(response.css('input::attr(value)').get(), 'aiofox')

    async def test_actions_follow_the_wait_for_selector(self):
        await self.handler.download_request(
            self.page_request(playwright_wait_for='#app', playwright_page_action={'click': '#more'}),
            self.spider)
        page = self.browser.contexts[0].pages[0]
        self.assertEqual([step[0] for step in page.actions], ['wait_for', 'click'])

    async def test_a_single_action_is_accepted_without_a_list(self):
        await self.handler.download_request(
            self.page_request(playwright_page_action={'click': '#more'}), self.spider)
        self.assertEqual(self.browser.contexts[0].pages[0].actions[0][:2], ('click', '#more'))

    async def test_a_callable_action_receives_the_page(self):
        seen = []

        async def coroutine_function(page):
            seen.append(page)
            await page.fill('#name', 'zeta')

        def function_returning_the_awaitable(page):
            return page.fill('#name', 'iota')

        for action, value in ((coroutine_function, 'zeta'), (function_returning_the_awaitable, 'iota')):
            response = await self.handler.download_request(
                self.page_request(playwright_page_action=action), self.spider)
            self.assertEqual(response.css('input::attr(value)').get(), value)
        self.assertEqual(seen, [self.browser.contexts[0].pages[0]])

    async def test_malformed_actions_are_reported(self):
        cases = [
            ({'tap': '#more'}, "unknown page action 'tap'"),
            ({'click': '#a', 'fill': ['#b', 'c']}, 'one instruction'),
            (['click'], 'one instruction'),
            ({'fill': '#name'}, '"fill" takes [selector, value]'),
        ]
        for action, fragment in cases:
            with self.subTest(action=action):
                with self.assertRaises(aiofox_exceptions.DownloadError) as caught:
                    await self.handler.download_request(
                        self.page_request(playwright_page_action=action), self.spider)
                self.assertIn(fragment, str(caught.exception))
                self.assertIn('http://example.com/page', str(caught.exception))
        # the pages are closed all the same
        self.assertTrue(all(page.closed for page in self.browser.contexts[0].pages))
        self.assertTrue(self.browser.contexts[0].closed)

    async def test_actions_share_the_time_budget_of_the_request(self):
        actions = [{'click': '#more'}, {'wait': 300}, {'click': '#again'}]
        await self.handler.download_request(
            self.page_request(playwright_timeout=5, playwright_page_action=actions), self.spider)
        page = self.browser.contexts[0].pages[0]
        self.assertEqual(page.goto_kwargs['timeout'], 5000)  # PLAYWRIGHT_PAGE_TIMEOUT is overridden
        first, wait, second = page.actions
        self.assertTrue(0 < first[2] <= 5000)
        self.assertTrue(0 < second[2] < first[2])  # the wait spent part of the budget

    async def test_an_action_timing_out_is_a_timeout_error(self):
        error = FakeError('Locator.click: Timeout 5000ms exceeded.')
        error.step = 'click'
        await self.handler.download_request(self.page_request(), self.spider)  # launches the browser
        self.browser.action_error = error
        with self.assertRaises(aiofox_exceptions.TimeoutError) as caught:
            await self.handler.download_request(
                self.page_request(playwright_page_action={'click': '#missing'}), self.spider)
        self.assertIn('http://example.com/page', str(caught.exception))
        self.assertTrue(self.browser.contexts[0].pages[0].closed)

    async def test_an_action_that_never_finishes_is_cut_off(self):
        async def hang(page):
            await asyncio.sleep(30)

        started = time.monotonic()
        with self.assertRaises(aiofox_exceptions.TimeoutError):
            await self.handler.download_request(
                self.page_request(playwright_timeout=0.2, playwright_page_action=hang), self.spider)
        self.assertLess(time.monotonic() - started, 10)

    async def test_an_invalid_page_timeout_is_reported(self):
        for value in (0, -1, 'soon'):
            with self.subTest(value=value):
                with self.assertRaises(aiofox_exceptions.DownloadError) as caught:
                    await self.handler.download_request(
                        self.page_request(playwright_timeout=value), self.spider)
                self.assertIn('playwright_timeout', str(caught.exception))

    # -- screenshots ---------------------------------------------------------

    async def test_screenshot_bytes_are_returned_in_the_meta(self):
        request = self.page_request(playwright_screenshot=True)
        await self.handler.download_request(request, self.spider)
        self.assertEqual(request.meta['playwright_screenshot'], PNG)
        self.assertNotIn('playwright_screenshot_file', request.meta)
        self.assertEqual(self.browser.contexts[0].pages[0].actions, [('screenshot', {})])

    async def test_screenshot_options_are_passed_to_playwright(self):
        options = {'full_page': True, 'type': 'jpeg', 'quality': 80}
        request = self.page_request(playwright_screenshot=options)
        await self.handler.download_request(request, self.spider)
        self.assertEqual(self.browser.contexts[0].pages[0].actions, [('screenshot', options)])
        self.assertEqual(request.meta['playwright_screenshot'], PNG)  # the image replaces the options

    async def test_a_screenshot_path_naming_an_image_is_the_file(self):
        with tempfile.TemporaryDirectory() as tmp:
            target = os.path.join(tmp, 'shots', 'page.png')  # created on the way
            request = self.page_request(playwright_screenshot_path=target)
            await self.handler.download_request(request, self.spider)
            self.assertEqual(os.path.normcase(request.meta['playwright_screenshot_file']),
                             os.path.normcase(os.path.abspath(target)))
            with open(target, 'rb') as f:
                self.assertEqual(f.read(), PNG)
            # the bytes are only handed out when they were asked for
            self.assertNotIn('playwright_screenshot', request.meta)
            self.assertEqual(self.browser.contexts[0].pages[0].actions,
                             [('screenshot', {'path': request.meta['playwright_screenshot_file']})])

    async def test_a_screenshot_path_naming_a_directory_hashes_the_url(self):
        with tempfile.TemporaryDirectory() as tmp:
            request = self.page_request(playwright_screenshot_path=tmp)
            await self.handler.download_request(request, self.spider)
            name = hashlib.sha1(b'http://example.com/page').hexdigest()[:16] + '.png'
            self.assertEqual(os.path.basename(request.meta['playwright_screenshot_file']), name)
            self.assertEqual(os.listdir(tmp), [name])

    async def test_the_screenshot_shows_the_page_after_the_actions(self):
        request = self.page_request(playwright_page_action={'fill': ['#name', 'aiofox']},
                                    playwright_screenshot=True)
        await self.handler.download_request(request, self.spider)
        self.assertEqual([step[0] for step in self.browser.contexts[0].pages[0].actions],
                         ['fill', 'screenshot'])

    # -- cookies and proxies -------------------------------------------------

    async def test_cookies_of_an_anonymous_request_get_a_context_of_their_own(self):
        await self.handler.download_request(self.page_request('/1', playwright_cookies={'sid': '7'}),
                                            self.spider)
        context = self.browser.contexts[0]
        self.assertEqual(context.cookie_batches, [[{'name': 'sid', 'value': '7', 'url': 'http://example.com/1'}]])
        # closed once done, and never handed to another request
        self.assertTrue(context.closed)
        self.assertEqual(self.pool.stats(),
                         {'connected': True, 'pooled': 0, 'idle': 0, 'one_off': 0, 'sessions': 0})

        await self.handler.download_request(self.page_request('/2'), self.spider)
        self.assertEqual(len(self.browser.contexts), 2)
        self.assertEqual(self.browser.contexts[1].cookie_batches, [])

    async def test_a_cookie_list_is_passed_on_as_it_is(self):
        cookies = [{'name': 'sid', 'value': '7', 'domain': 'example.com', 'path': '/', 'httpOnly': True}]
        await self.handler.download_request(self.page_request(playwright_cookies=cookies), self.spider)
        self.assertEqual(self.browser.contexts[0].cookie_batches, [cookies])

    async def test_the_context_of_a_failed_request_is_closed_too(self):
        self.factory.errors_per_launch.append([FakeError('Page.goto: Timeout 30000ms exceeded.')])
        with self.assertRaises(aiofox_exceptions.TimeoutError):
            await self.handler.download_request(self.page_request(playwright_cookies={'sid': '7'}),
                                                self.spider)
        self.assertTrue(self.browser.contexts[0].closed)
        self.assertEqual(self.pool.stats()['one_off'], 0)

    async def test_cookies_of_a_session_are_added_to_its_context(self):
        for value in ('1', '2'):
            await self.handler.download_request(
                self.page_request(session_id='login', playwright_cookies={'sid': value}), self.spider)
        self.assertEqual(len(self.browser.contexts), 1)
        self.assertEqual(self.browser.contexts[0].cookie_batches, [
            [{'name': 'sid', 'value': '1', 'url': 'http://example.com/page'}],
            [{'name': 'sid', 'value': '2', 'url': 'http://example.com/page'}]])

    async def test_a_proxy_of_an_anonymous_request_gets_a_context_of_its_own(self):
        await self.handler.download_request(self.page_request(playwright_proxy='http://proxy:8080'),
                                            self.spider)
        context = self.browser.contexts[0]
        self.assertEqual(context.kwargs, {'proxy': {'server': 'http://proxy:8080'}})
        self.assertTrue(context.closed)
        self.assertEqual(self.pool.stats()['pooled'], 0)

    async def test_a_session_keeps_the_proxy_it_started_with(self):
        await self.handler.download_request(
            self.page_request('/1', session_id='login', playwright_proxy='http://a:1'), self.spider)
        await self.handler.download_request(
            self.page_request('/2', session_id='login', playwright_proxy='http://b:2'), self.spider)
        self.assertEqual(len(self.browser.contexts), 1)
        self.assertEqual(self.browser.contexts[0].kwargs, {'proxy': {'server': 'http://a:1'}})
        self.handler.logger.warning.assert_called_once()
        template, values = (self.handler.logger.warning.call_args.args[0],
                            self.handler.logger.warning.call_args.kwargs)
        self.assertIn('login', template.format(**values))

        # said once per session, whoever asks again
        await self.handler.download_request(
            self.page_request('/3', session_id='login', playwright_proxy='http://b:2'), self.spider)
        self.handler.logger.warning.assert_called_once()

        # a session started without a proxy cannot gain one either
        await self.handler.download_request(self.page_request(session_id='bare'), self.spider)
        await self.handler.download_request(
            self.page_request(session_id='bare', playwright_proxy='http://b:2'), self.spider)
        self.assertEqual(self.handler.logger.warning.call_count, 2)

        # a proxy given as a dict reaches the context as it is
        await self.handler.download_request(
            self.page_request(session_id='other', playwright_proxy={'server': 'http://c:3', 'username': 'u'}),
            self.spider)
        self.assertEqual(self.browser.contexts[2].kwargs,
                         {'proxy': {'server': 'http://c:3', 'username': 'u'}})


if __name__ == '__main__':
    unittest.main()

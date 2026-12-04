"""The HTTP handlers keep their connections open between requests, keep what
is per request per request (the cookies), verify TLS certificates unless told
not to, and close what they opened. A real local server counts its
connections."""
import asyncio
import importlib.util
import json
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import aiohttp
import requests

from aiofox import call_grace_instance
from aiofox.core.downloader.handlers.aiohttp import AioHttpDownloadHandler
from aiofox.core.downloader.handlers.httpx import HttpxDownloadHandler
from aiofox.core.downloader.handlers.requests import RequestsDownloadHandler
from aiofox.http import Request
from aiofox.http.response.text import TextResponse
from aiofox.settings import Settings
from aiofox.utils.log import LogFormatter, logger

from test_crawl_e2e import _CrawlCase

SPIDER = SimpleNamespace(name='handlers')


def setUpModule():
    # the engine logs at import time with the default DEBUG level; keep test output readable
    LogFormatter.get_logger(logger, settings=Settings({'LOG_LEVEL': 'CRITICAL'}))


def installed_handlers():
    """The HTTP handlers whose library is installed (curl_cffi is an optional extra)."""
    handlers = [HttpxDownloadHandler, AioHttpDownloadHandler, RequestsDownloadHandler]
    if importlib.util.find_spec('curl_cffi') is not None:
        from aiofox.core.downloader.handlers.curl_cffi import CurlCffiDownloadHandler
        handlers.append(CurlCffiDownloadHandler)
    return handlers


def make_handler(cls, **settings):
    """A handler built the way Downloader builds it, saying nothing and keeping no logs."""
    crawler = SimpleNamespace(settings=Settings({'DOWNLOAD_TIMEOUT': 10, **settings}))
    handler = call_grace_instance(cls, crawler.settings, crawler)
    handler.di = {'response': TextResponse}
    handler.logger = MagicMock()
    return handler


def library_answer():
    """What the HTTP libraries answer, as the handlers read it."""
    answer = MagicMock()
    answer.url = 'http://example.com/'
    answer.status = answer.status_code = 200
    answer.headers = {}
    answer.cookies = {}
    answer.content = b''
    answer.aread = AsyncMock(return_value=b'')
    answer.read = AsyncMock(return_value=b'')
    return answer


class TestHandlerConnections(_CrawlCase):
    """Real handlers against the local server: how many connections a dozen
    requests take, and what the server is sent."""

    def handler(self, cls, **settings):
        handler = make_handler(cls, **settings)
        self.addAsyncCleanup(handler.close)
        return handler

    async def fetch(self, handler, path='/a', **kwargs):
        return await handler.download_request(Request(f'{self.base}{path}', **kwargs), SPIDER)

    async def test_connections_stay_open_between_requests(self):
        for cls in installed_handlers():
            with self.subTest(handler=cls.__name__):
                before, hits = self.server.connections, self.hits('/a')
                handler = self.handler(cls)
                for _ in range(12):
                    response = await self.fetch(handler)
                    self.assertEqual(response.status, 200)
                self.assertEqual(self.hits('/a') - hits, 12)
                # one connection served all twelve requests
                self.assertEqual(self.server.connections - before, 1)

    async def test_without_keep_alive_every_request_has_a_connection_of_its_own(self):
        for cls in installed_handlers():
            with self.subTest(handler=cls.__name__):
                before = self.server.connections
                handler = self.handler(cls, DOWNLOAD_KEEP_ALIVE=False)
                for _ in range(12):
                    await self.fetch(handler)
                self.assertEqual(self.server.connections - before, 12)

    async def test_cookies_go_with_the_request_and_stay_there(self):
        for cls in installed_handlers():
            with self.subTest(handler=cls.__name__):
                handler = self.handler(cls)
                # the page sets two cookies
                await self.fetch(handler, '/cookies/set', cookies={'a': '1'})
                echoed = json.loads((await self.fetch(handler, '/echo')).text)
                # nothing of the request before, nor of what the page set, reaches the next one
                self.assertNotIn('cookie', echoed)
                echoed = json.loads((await self.fetch(handler, '/echo', cookies={'c': '3'})).text)
                self.assertEqual(echoed['cookie'], 'c=3')

    async def test_cookies_follow_the_redirects_the_library_follows(self):
        for cls in installed_handlers():
            with self.subTest(handler=cls.__name__):
                handler = self.handler(cls)
                # the redirecting page sets a cookie of its own
                response = await self.fetch(handler, '/cookies/redirect', cookies={'c': '3'})
                echoed = json.loads(response.text)
                self.assertEqual(sorted(echoed['cookie'].split('; ')), ['c=3', 'hop=1'])

    async def test_requests_in_flight_get_a_connection_each_and_later_ones_reuse_them(self):
        for cls in installed_handlers():
            with self.subTest(handler=cls.__name__):
                before = self.server.connections
                handler = self.handler(cls)
                await asyncio.gather(*(self.fetch(handler) for _ in range(6)))
                in_flight = self.server.connections - before
                self.assertLessEqual(in_flight, 6)
                for _ in range(12):
                    await self.fetch(handler)
                # nothing more was opened for them
                self.assertEqual(self.server.connections - before, in_flight)

    async def test_close_ends_the_connections(self):
        for cls in installed_handlers():
            with self.subTest(handler=cls.__name__):
                handler = self.handler(cls)
                await self.fetch(handler)
                await handler.close()
                before = self.server.connections
                await self.fetch(handler)
                self.assertEqual(self.server.connections - before, 1)


class TestHandlerTlsFlags(unittest.IsolatedAsyncioTestCase):
    """The HTTP libraries are replaced by stand-ins: what the handlers ask of them."""

    def handler(self, cls, **settings):
        handler = make_handler(cls, **settings)
        self.addAsyncCleanup(handler.close)
        return handler

    async def test_httpx_verifies_certificates_unless_told_otherwise(self):
        for verify in (True, False):
            with self.subTest(verify=verify), patch('httpx.AsyncClient') as client_cls:
                client = client_cls.return_value
                client.aclose = AsyncMock()
                client.request = AsyncMock(return_value=library_answer())
                handler = self.handler(HttpxDownloadHandler, DOWNLOAD_TLS_VERIFY=verify)
                for _ in range(2):
                    await handler.download_request(Request('http://example.com/'), SPIDER)
                self.assertIs(client_cls.call_args.kwargs['verify'], verify)
                # one client for the two requests
                self.assertEqual(client_cls.call_count, 1)
                # said once, not with every request
                self.assertEqual(handler.logger.warning.call_count, 0 if verify else 1)

    async def test_aiohttp_verifies_certificates_unless_told_otherwise(self):
        for verify in (True, False):
            with self.subTest(verify=verify), patch('aiohttp.TCPConnector') as connector, \
                    patch('aiohttp.ClientSession') as session_cls:
                session = session_cls.return_value
                session.closed = False
                session.close = AsyncMock()
                session.request.return_value.__aenter__.return_value = library_answer()
                handler = self.handler(AioHttpDownloadHandler, DOWNLOAD_TLS_VERIFY=verify)
                for _ in range(2):
                    await handler.download_request(Request('http://example.com/'), SPIDER)
                self.assertIs(connector.call_args.kwargs['ssl'], verify)
                # one session for the two requests
                self.assertEqual(session_cls.call_count, 1)
                # said once, not with every request
                self.assertEqual(handler.logger.warning.call_count, 0 if verify else 1)

    async def test_aiohttp_empties_the_cookie_jar_of_the_session_after_each_request(self):
        with patch('aiohttp.ClientSession') as session_cls:
            session = session_cls.return_value
            session.request.return_value.__aenter__.return_value = library_answer()
            handler = self.handler(AioHttpDownloadHandler)
            for _ in range(2):
                await handler.download_request(Request('http://example.com/', cookies={'a': '1'}), SPIDER)

            # one session for the two requests, with an ordinary jar: the cookies of the
            # request, and those its redirects set, stay in it for the way, no longer
            self.assertEqual(session_cls.call_count, 1)
            self.assertIsInstance(session_cls.call_args.kwargs['cookie_jar'], aiohttp.CookieJar)
            self.assertEqual(session.cookie_jar.clear.call_count, 2)

    async def test_requests_verifies_certificates_unless_told_otherwise(self):
        for verify in (True, False):
            with self.subTest(verify=verify), patch.object(requests, 'Session') as session_cls:
                session_cls.return_value.request.return_value = library_answer()
                handler = self.handler(RequestsDownloadHandler, DOWNLOAD_TLS_VERIFY=verify)
                for _ in range(2):
                    await handler.download_request(Request('http://example.com/'), SPIDER)
                # one session for the two requests
                self.assertEqual(session_cls.call_count, 1)
                self.assertIs(session_cls.return_value.request.call_args.kwargs['verify'], verify)
                self.assertEqual(handler.logger.warning.call_count, 0 if verify else 1)

    @unittest.skipUnless(importlib.util.find_spec('curl_cffi'), 'curl_cffi is not installed')
    async def test_curl_cffi_verifies_certificates_and_keeps_no_cookies(self):
        from aiofox.core.downloader.handlers.curl_cffi import CurlCffiDownloadHandler
        for verify in (True, False):
            with self.subTest(verify=verify), \
                    patch('aiofox.core.downloader.handlers.curl_cffi.AsyncSession') as session_cls:
                session = session_cls.return_value
                session.close = AsyncMock()
                session.request = AsyncMock(return_value=library_answer())
                handler = self.handler(CurlCffiDownloadHandler, DOWNLOAD_TLS_VERIFY=verify)
                await handler.download_request(Request('http://example.com/'), SPIDER)
                self.assertIs(session.request.call_args.kwargs['verify'], verify)
                self.assertTrue(session.request.call_args.kwargs['discard_cookies'])


if __name__ == '__main__':
    unittest.main()

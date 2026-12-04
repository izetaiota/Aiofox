"""httpx is replaced by a stand-in: what the handler asks of it, how it hands
out its clients and how it reports the library's failures. What reaches a
server, and how many connections it takes, is in test_handler_connections.py.
"""
import asyncio
import ssl
import unittest
from unittest.mock import AsyncMock, MagicMock, patch

import httpx

from aiofox import exceptions as aiofox_exceptions
from aiofox.core.downloader.handlers.httpx import HttpxDownloadHandler
from aiofox.http import Request
from aiofox.http.response.text import TextResponse
from aiofox.settings import Settings
from aiofox.spider import Spider

PROXY_A = 'http://a.example:8080'
PROXY_B = 'http://b.example:8080'


class _Spider(Spider):
    name = 'httpx_handler'


class TestHttpxHandler(unittest.IsolatedAsyncioTestCase):

    def setUp(self):
        self.spider = _Spider()
        self.client_patch = patch('httpx.AsyncClient')
        self.client_cls = self.client_patch.start()
        # every client the handler makes is this stand-in
        self.client = self.client_cls.return_value
        self.client.aclose = AsyncMock()
        self.answer = MagicMock()
        self.answer.url = 'https://example.com/'
        self.answer.status_code = 200
        self.answer.headers = {}
        self.answer.cookies = {}
        self.answer.aread = AsyncMock(return_value=b'response content')
        self.client.request = AsyncMock(return_value=self.answer)
        self.handler = self.handler_with()

    def tearDown(self):
        self.client_patch.stop()

    def handler_with(self, **settings):
        handler = HttpxDownloadHandler(Settings({'DOWNLOAD_TIMEOUT': 10, **settings}), MagicMock())
        handler.logger = MagicMock()
        handler.di = {'response': TextResponse}
        return handler

    async def fetch(self, handler=None, url='https://example.com/', **kwargs):
        return await (handler or self.handler).download_request(Request(url, **kwargs), self.spider)

    async def hold_the_requests(self, count, handler=None, **kwargs):
        """Make *count* requests of *handler* wait until the gate they return is
        set; the requests made after they are in are not held."""
        gate = asyncio.Event()
        entered = 0

        async def slow(*args, **request_kwargs):
            nonlocal entered
            entered += 1
            await gate.wait()
            return self.answer

        self.client.request.side_effect = slow
        tasks = [asyncio.create_task(self.fetch(handler, **kwargs)) for _ in range(count)]
        while entered < count:
            await asyncio.sleep(0)
        self.client.request.side_effect = None
        return gate, tasks

    async def test_a_successful_request(self):
        response = await self.fetch()

        args, kwargs = self.client.request.call_args
        self.assertEqual(args, ('GET', 'https://example.com/'))
        self.assertEqual(kwargs['timeout'], 10)
        self.assertEqual(kwargs['headers'], {})
        self.assertIs(kwargs['follow_redirects'], True)
        for absent in ('cookies', 'data', 'json'):
            self.assertNotIn(absent, kwargs)
        self.answer.aread.assert_awaited_once()
        self.assertIsInstance(response, TextResponse)
        self.assertEqual((response.status, response.body), (200, b'response content'))

    async def test_a_bytes_body_goes_as_content(self):
        await self.fetch(method='POST', body=b'raw-bytes')

        kwargs = self.client.request.call_args.kwargs
        self.assertEqual(kwargs['content'], b'raw-bytes')
        self.assertNotIn('data', kwargs)

    async def test_a_form_body_goes_as_data_and_json_as_json(self):
        await self.fetch(method='POST', body={'a': '1'})
        self.assertEqual(self.client.request.call_args.kwargs['data'], {'a': '1'})
        await self.fetch(method='POST', json={'a': 1})
        self.assertEqual(self.client.request.call_args.kwargs['json'], {'a': 1})

    async def test_the_cookies_of_the_request_go_into_the_jar_of_its_client(self):
        await self.fetch(cookies={'a': '1'})

        self.client.cookies.update.assert_called_once_with({'a': '1'})
        self.assertNotIn('cookies', self.client.request.call_args.kwargs)

    async def test_the_jar_is_emptied_when_the_request_is_over(self):
        self.client.request.side_effect = httpx.TimeoutException('Timeout')

        with self.assertRaises(aiofox_exceptions.TimeoutError):
            await self.fetch(cookies={'a': '1'})

        # the next request through this client starts without a=1, and without what the response set
        self.client.cookies.clear.assert_called_once()
        self.handler.logger.warning.assert_called_once()

    async def test_the_redirect_choice_goes_with_the_request(self):
        await self.fetch(meta={'allow_redirects': False})

        self.assertIs(self.client.request.call_args.kwargs['follow_redirects'], False)

    async def test_a_connection_error_is_reported_as_one(self):
        self.client.request.side_effect = httpx.RequestError('Connection error')

        with self.assertRaises(aiofox_exceptions.ConnectionError):
            await self.fetch()

        self.handler.logger.warning.assert_called_once()

    async def test_anything_else_is_a_download_error(self):
        self.client.request.side_effect = ValueError('Unexpected error')

        with self.assertRaises(aiofox_exceptions.DownloadError):
            await self.fetch()

        self.handler.logger.error.assert_called_once()

    async def test_a_proxy_is_taken_when_the_client_is_made(self):
        for _ in range(2):
            await self.fetch(meta={'proxy': PROXY_A})

        # one client for the proxy, whichever request goes through it
        self.assertEqual(self.client_cls.call_count, 1)
        self.assertEqual(self.client_cls.call_args.kwargs['proxy'], PROXY_A)
        self.assertNotIn('mounts', self.client_cls.call_args.kwargs)
        self.client.aclose.assert_not_awaited()

    async def test_another_proxy_gets_a_client_of_its_own(self):
        for proxy in (PROXY_A, PROXY_B, PROXY_A):
            await self.fetch(meta={'proxy': proxy})

        self.assertEqual(self.client_cls.call_count, 2)
        self.assertEqual([made.kwargs['proxy'] for made in self.client_cls.call_args_list], [PROXY_A, PROXY_B])

    async def test_a_proxy_per_url_scheme_goes_into_mounts(self):
        await self.fetch(meta={'proxy': {'http://': 'http://proxy.example.com:8080'}})

        mounts = self.client_cls.call_args.kwargs['mounts']
        self.assertIsInstance(mounts['http://'], httpx.AsyncHTTPTransport)

    async def test_requests_in_flight_get_a_client_each(self):
        gate, tasks = await self.hold_the_requests(3)

        # no request waits for the client of another: three are in flight, three clients
        self.assertEqual(self.client_cls.call_count, 3)
        gate.set()
        await asyncio.gather(*tasks)
        # and the requests to come make do with them
        for _ in range(5):
            await self.fetch()
        self.assertEqual(self.client_cls.call_count, 3)
        self.client.aclose.assert_not_awaited()

    async def test_beyond_the_limit_a_proxy_gives_up_its_clients(self):
        handler = self.handler_with()
        handler.CLIENT_LIMIT = 1
        await self.fetch(handler, meta={'proxy': PROXY_A})
        await self.fetch(handler, meta={'proxy': PROXY_B})

        # the client of the first proxy was closed for the second's
        self.assertEqual(self.client_cls.call_count, 2)
        self.assertEqual(self.client.aclose.await_count, 1)
        await self.fetch(handler, meta={'proxy': PROXY_A})
        self.assertEqual(self.client_cls.call_count, 3)
        self.assertEqual(self.client.aclose.await_count, 2)

    async def test_a_request_still_on_when_its_proxy_gives_up(self):
        handler = self.handler_with()
        handler.CLIENT_LIMIT = 1
        gate, tasks = await self.hold_the_requests(1, handler, meta={'proxy': PROXY_A})
        await self.fetch(handler, meta={'proxy': PROXY_B})

        gate.set()
        await asyncio.gather(*tasks)

        # nothing waits for the first proxy any more: its client is closed with the request
        self.assertEqual(self.client_cls.call_count, 2)
        self.assertEqual(self.client.aclose.await_count, 1)

    async def test_clients_over_the_idle_limit_are_closed(self):
        handler = self.handler_with()
        handler.IDLE_LIMIT = 1
        gate, tasks = await self.hold_the_requests(3, handler)

        gate.set()
        await asyncio.gather(*tasks)

        # one client waits for the requests to come, the two others are closed
        self.assertEqual(self.client_cls.call_count, 3)
        self.assertEqual(self.client.aclose.await_count, 2)

    async def test_cipher_suites_get_a_client_each(self):
        handler = self.handler_with(TLS_CIPHERS=True)
        with patch('aiofox.core.downloader.handlers._utils.random.randrange',
                   side_effect=[0, 1, 0, 1, 2]):
            for _ in range(5):
                await self.fetch(handler)

        self.assertEqual(self.client_cls.call_count, 3)
        for made in self.client_cls.call_args_list:
            self.assertIsInstance(made.kwargs['verify'], ssl.SSLContext)

    async def test_without_keep_alive_the_client_is_closed_with_the_request(self):
        handler = self.handler_with(DOWNLOAD_KEEP_ALIVE=False)
        for _ in range(2):
            await self.fetch(handler)

        self.assertEqual(self.client_cls.call_count, 2)
        self.assertEqual(self.client.aclose.await_count, 2)

    async def test_close_closes_the_idle_clients(self):
        await self.fetch(meta={'proxy': PROXY_A})
        await self.fetch(meta={'proxy': PROXY_B})

        await self.handler.close()

        self.assertEqual(self.client.aclose.await_count, 2)


if __name__ == '__main__':
    unittest.main()

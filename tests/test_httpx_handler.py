import unittest
from unittest.mock import AsyncMock, MagicMock, patch

import httpx

from aiofox import exceptions as aiofox_exceptions
from aiofox.core.downloader.handlers.httpx import HttpxDownloadHandler
from aiofox.settings import Settings


class TestHttpxHandler(unittest.IsolatedAsyncioTestCase):
    """Test error handling, proxy, and request body handling in HttpxDownloadHandler."""

    def setUp(self):
        self.settings = Settings({'DOWNLOAD_TIMEOUT': 10})

        self.crawler = MagicMock()
        self.crawler.settings = self.settings

        self.spider = MagicMock()
        self.spider.name = 'test_spider'

        self.request = MagicMock()
        self.request.url = 'https://example.com'
        self.request.method = 'GET'
        self.request.headers = {}
        self.request.cookies = {}
        self.request.body = b''
        self.request.json = None
        self.request.meta = {}

        self.handler = HttpxDownloadHandler(self.settings, self.crawler)
        self.handler.logger = MagicMock()

        self.mock_response_cls = MagicMock()
        self.handler.di = MagicMock()
        self.handler.di.get.side_effect = (
            lambda key: aiofox_exceptions if key == 'exceptions' else self.mock_response_cls
        )

        self.client_patch = patch('httpx.AsyncClient')
        self.mock_client_cls = self.client_patch.start()
        self.mock_client = AsyncMock()
        self.mock_client_cls.return_value.__aenter__.return_value = self.mock_client

        self.mock_http_response = MagicMock()
        self.mock_http_response.url = 'https://example.com'
        self.mock_http_response.status_code = 200
        self.mock_http_response.headers = {}
        self.mock_http_response.cookies = {}
        self.mock_http_response.aread = AsyncMock(return_value=b'response content')

        self.mock_client.request.return_value = self.mock_http_response

    def tearDown(self):
        self.client_patch.stop()

    async def test_successful_request(self):
        """Test that a successful request returns a response object."""
        response = await self.handler.download_request(self.request, self.spider)

        self.mock_client.request.assert_called_once()
        args, kwargs = self.mock_client.request.call_args
        self.assertEqual(args[0], 'GET')
        self.assertEqual(args[1], 'https://example.com')
        self.assertNotIn('data', kwargs)
        self.assertNotIn('json', kwargs)

        self.mock_http_response.aread.assert_awaited_once()
        self.mock_response_cls.assert_called_once()
        self.assertEqual(response, self.mock_response_cls.return_value)

    async def test_bytes_body_uses_content_kwarg(self):
        """Test raw bytes body uses httpx `content=` to avoid DeprecationWarning."""
        self.request.method = 'POST'
        self.request.body = b'raw-bytes'

        await self.handler.download_request(self.request, self.spider)

        _, kwargs = self.mock_client.request.call_args
        self.assertEqual(kwargs['content'], b'raw-bytes')
        self.assertNotIn('data', kwargs)

    async def test_timeout_exception(self):
        """Test that a timeout exception is mapped to aiofox TimeoutError."""
        self.mock_client.request.side_effect = httpx.TimeoutException('Timeout')

        with self.assertRaises(aiofox_exceptions.TimeoutError):
            await self.handler.download_request(self.request, self.spider)

        self.handler.logger.warning.assert_called_once()

    async def test_request_error(self):
        """Test that a request error is mapped to aiofox ConnectionError."""
        self.mock_client.request.side_effect = httpx.RequestError('Connection error')

        with self.assertRaises(aiofox_exceptions.ConnectionError):
            await self.handler.download_request(self.request, self.spider)

        self.handler.logger.warning.assert_called_once()

    async def test_unexpected_error(self):
        """Test that an unexpected error is mapped to aiofox DownloadError."""
        self.mock_client.request.side_effect = ValueError('Unexpected error')

        with self.assertRaises(aiofox_exceptions.DownloadError):
            await self.handler.download_request(self.request, self.spider)

        self.handler.logger.error.assert_called_once()

    async def test_proxy_configuration(self):
        """Test string proxy uses httpx >= 0.28 `proxy=` argument."""
        self.request.meta['proxy'] = 'http://proxy.example.com:8080'

        await self.handler.download_request(self.request, self.spider)

        _, kwargs = self.mock_client_cls.call_args
        self.assertEqual(kwargs['proxy'], 'http://proxy.example.com:8080')
        self.assertNotIn('proxies', kwargs)
        self.handler.logger.debug.assert_called_once()

    async def test_dict_proxy_configuration(self):
        """Test dict proxy is converted to httpx >= 0.28 `mounts=`."""
        self.request.meta['proxy'] = {'http://': 'http://proxy.example.com:8080'}

        await self.handler.download_request(self.request, self.spider)

        _, kwargs = self.mock_client_cls.call_args
        self.assertIn('mounts', kwargs)
        self.assertIsInstance(kwargs['mounts']['http://'], httpx.AsyncHTTPTransport)


if __name__ == '__main__':
    unittest.main()

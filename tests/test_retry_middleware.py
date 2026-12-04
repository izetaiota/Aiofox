import unittest
from datetime import datetime, timedelta, timezone
from email.utils import format_datetime
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import httpx
import requests
from multidict import CIMultiDict

import aiofox.exceptions as aiofox_exceptions
from aiofox.http import Request
from aiofox.http.response.text import TextResponse
from aiofox.libs.downloadermiddlewares.retry import RetryMiddleware
from aiofox.settings import Settings

RETRY_MODULE = 'aiofox.libs.downloadermiddlewares.retry'


class _Stats:
    def __init__(self):
        self.values = {}

    def inc_value(self, key, count=1, start=0, spider=None):
        self.values[key] = self.values.setdefault(key, start) + count


def make_middleware(**settings):
    crawler = SimpleNamespace(settings=Settings(settings), stats=_Stats())
    middleware = RetryMiddleware(crawler)
    middleware.logger = MagicMock()
    return middleware


def response(status, headers=None):
    return TextResponse('http://example.com/p', status=status, headers=headers or {}, body=b'')


class TestRetryMiddleware(unittest.IsolatedAsyncioTestCase):

    def setUp(self):
        self.spider = SimpleNamespace(name='retry')
        self.sleep = AsyncMock()
        patcher = patch(f'{RETRY_MODULE}._sleep', new=self.sleep)
        patcher.start()
        self.addCleanup(patcher.stop)

    async def test_retries_retryable_status_codes(self):
        middleware = make_middleware(RETRY_BACKOFF_BASE=0.5)
        result = await middleware.process_response(
            Request('http://example.com/p'), response(503), self.spider)
        self.assertIsInstance(result, Request)
        self.assertNotIsInstance(result, TextResponse)
        self.assertEqual(result.meta['retry_times'], 1)
        self.assertTrue(result.dont_filter)
        self.assertEqual(result.priority, -1)  # RETRY_PRIORITY_ADJUST
        self.assertEqual(middleware.stats.values['retry/count'], 1)
        self.assertEqual(middleware.stats.values['retry/status_code_count/503'], 1)
        self.sleep.assert_awaited_once_with(0.5)

    async def test_non_retryable_status_is_returned_unchanged(self):
        middleware = make_middleware()
        for status in (200, 301, 403, 404):
            resp = response(status)
            self.assertIs(await middleware.process_response(
                Request('http://example.com/p'), resp, self.spider), resp)
        self.sleep.assert_not_awaited()

    async def test_gives_up_after_retry_times(self):
        middleware = make_middleware(RETRY_TIMES=2, RETRY_BACKOFF_BASE=0)
        request = Request('http://example.com/p')
        resp = response(500)

        first = await middleware.process_response(request, resp, self.spider)
        second = await middleware.process_response(first, resp, self.spider)
        last = await middleware.process_response(second, resp, self.spider)

        self.assertEqual(first.meta['retry_times'], 1)
        self.assertEqual(second.meta['retry_times'], 2)
        self.assertIs(last, resp)  # the third failure is returned, not retried
        self.assertEqual(middleware.stats.values['retry/count'], 2)
        self.assertEqual(middleware.stats.values['retry/max_reached'], 1)
        middleware.logger.warning.assert_called_once()

    async def test_backoff_is_exponential_and_capped(self):
        middleware = make_middleware(RETRY_TIMES=5, RETRY_BACKOFF_BASE=1, RETRY_BACKOFF_MAX=3)
        self.assertEqual([middleware._backoff_delay(n) for n in range(1, 6)], [1, 2, 3, 3, 3])

    async def test_dont_retry_meta_disables_retry(self):
        middleware = make_middleware()
        request = Request('http://example.com/p', meta={'dont_retry': True})
        resp = response(503)
        self.assertIs(await middleware.process_response(request, resp, self.spider), resp)
        self.assertIsNone(await middleware.process_exception(
            request, aiofox_exceptions.TimeoutError('slow'), self.spider))

    async def test_retries_timeout_and_connection_errors(self):
        middleware = make_middleware(RETRY_BACKOFF_BASE=0)
        for exc in (aiofox_exceptions.TimeoutError('t'), aiofox_exceptions.ConnectionError('c'),
                    TimeoutError(), ConnectionResetError()):
            result = await middleware.process_exception(
                Request('http://example.com/p'), exc, self.spider)
            self.assertIsInstance(result, Request, msg=type(exc).__name__)
        self.assertEqual(middleware.stats.values['retry/count'], 4)
        # aiofox's TimeoutError and the built-in one are counted separately
        self.assertEqual(
            middleware.stats.values['retry/exception_type_count/aiofox.exceptions.TimeoutError'], 1)
        self.assertEqual(
            middleware.stats.values['retry/exception_type_count/builtins.TimeoutError'], 1)

    async def test_other_exceptions_are_not_retried(self):
        middleware = make_middleware()
        for exc in (ValueError('bug'), aiofox_exceptions.NotSupported('nope'),
                    aiofox_exceptions.NotConfigured()):
            self.assertIsNone(await middleware.process_exception(
                Request('http://example.com/p'), exc, self.spider))
        self.sleep.assert_not_awaited()

    async def test_retry_after_seconds_is_honored(self):
        middleware = make_middleware(RETRY_BACKOFF_BASE=0)
        resp = response(429, headers={b'Retry-After': b'7'})
        result = await middleware.process_response(Request('http://example.com/p'), resp, self.spider)
        self.assertIsInstance(result, Request)
        self.sleep.assert_awaited_once_with(7)

    async def test_retry_after_http_date_is_honored(self):
        middleware = make_middleware(RETRY_BACKOFF_BASE=0)
        retry_at = datetime.now(timezone.utc) + timedelta(seconds=20)
        resp = response(503, headers={b'Retry-After': format_datetime(retry_at, usegmt=True).encode()})
        result = await middleware.process_response(Request('http://example.com/p'), resp, self.spider)
        self.assertIsInstance(result, Request)
        delay = self.sleep.await_args.args[0]
        self.assertTrue(15 <= delay <= 20, delay)

    async def test_retry_after_above_max_after_gives_up(self):
        middleware = make_middleware(RETRY_BACKOFF_BASE=0, RETRY_MAX_AFTER=60)
        resp = response(429, headers={b'Retry-After': b'3600'})
        self.assertIs(await middleware.process_response(
            Request('http://example.com/p'), resp, self.spider), resp)
        self.assertEqual(middleware.stats.values['retry/max_reached'], 1)
        self.sleep.assert_not_awaited()

    async def test_retry_after_is_capped_at_max_after(self):
        # a Retry-After within RETRY_MAX_AFTER wins over a shorter backoff
        middleware = make_middleware(RETRY_BACKOFF_BASE=1, RETRY_MAX_AFTER=60)
        resp = response(503, headers={b'Retry-After': b'3'})
        result = await middleware.process_response(Request('http://example.com/p'), resp, self.spider)
        self.assertIsInstance(result, Request)
        self.sleep.assert_awaited_once_with(3)

    async def test_retry_after_is_only_read_for_429_and_503(self):
        middleware = make_middleware(RETRY_BACKOFF_BASE=0)
        resp = response(500, headers={b'Retry-After': b'30'})
        await middleware.process_response(Request('http://example.com/p'), resp, self.spider)
        self.sleep.assert_not_awaited()

    async def test_retry_after_is_read_whatever_the_headers(self):
        # the response headers are whatever the handler's library produced. httpx's refuse a
        # lookup with a bytes key, which took a 429 or 503 without Retry-After down with an error
        # instead of retrying it
        library_headers = {
            'httpx': httpx.Headers({'Content-Type': 'text/html'}),
            'aiohttp': CIMultiDict({'Content-Type': 'text/html'}),
            'requests': requests.structures.CaseInsensitiveDict({'Content-Type': 'text/html'}),
            'Playwright': {b'Content-Type': b'text/html'},
        }
        for name, headers in library_headers.items():
            with self.subTest(without_retry_after=name):
                middleware = make_middleware(RETRY_BACKOFF_BASE=0)
                result = await middleware.process_response(
                    Request('http://example.com/p'), response(503, headers=headers), self.spider)
                self.assertIsInstance(result, Request)
            with self.subTest(with_retry_after=name):
                middleware = make_middleware(RETRY_BACKOFF_BASE=0)
                headers['Retry-After'] = '7'
                result = await middleware.process_response(
                    Request('http://example.com/p'), response(429, headers=headers), self.spider)
                self.assertIsInstance(result, Request)
                self.assertEqual(self.sleep.await_args.args[0], 7)

    async def test_disabled_raises_not_configured(self):
        with self.assertRaises(aiofox_exceptions.NotConfigured):
            make_middleware(RETRY_ENABLED=False)

    async def test_retried_request_keeps_the_original_payload(self):
        middleware = make_middleware(RETRY_BACKOFF_BASE=0)
        original = Request('http://example.com/p', method='POST', body=b'a=1',
                           headers={b'X': b'1'}, meta={'session_id': 's1'})
        retried = await middleware.process_exception(
            original, aiofox_exceptions.TimeoutError('t'), self.spider)
        self.assertEqual(retried.method, 'POST')
        self.assertEqual(retried.body, b'a=1')
        self.assertEqual(retried.headers, {b'X': b'1'})
        self.assertEqual(retried.meta['session_id'], 's1')
        # the original request object is left untouched
        self.assertNotIn('retry_times', original.meta)
        self.assertFalse(original.dont_filter)


if __name__ == '__main__':
    unittest.main()

"""The built-in downloader middlewares: header helpers, error mapping, cache.

Each middleware is built the way the middleware manager builds it (through the
crawler's dependency injection) from settings. The full crawls through them
are in ``test_middlewares_e2e.py``.
"""
import asyncio
import json
import os
import pickle
import tempfile
import time
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import aiohttp
import httpx
import requests
from anti_header import Headers as AntiHeaders
from multidict import CIMultiDict

from aiofox import call_grace_instance
from aiofox import exceptions as aiofox_exceptions
from aiofox.core.downloader.handlers._errors import raise_download_error, translate_exception
from aiofox.crawler import Crawler
from aiofox.exceptions import HttpError, NotConfigured
from aiofox.http import Request, TextResponse
from aiofox.libs.downloadermiddlewares.autothrottle import AutoThrottleMiddleware
from aiofox.libs.downloadermiddlewares.bandetect import BanDetectionMiddleware
from aiofox.libs.downloadermiddlewares.cookies import CookiesMiddleware
from aiofox.libs.downloadermiddlewares.debug import VerboseLoggingMiddleware
from aiofox.libs.downloadermiddlewares.defaultheaders import DefaultHeadersMiddleware
from aiofox.libs.downloadermiddlewares.hybridrouting import HybridRoutingMiddleware
from aiofox.libs.downloadermiddlewares.httperror import HttpErrorMiddleware
from aiofox.libs.downloadermiddlewares.proxypool import ProxyPoolMiddleware
from aiofox.libs.downloadermiddlewares.snapshot import SnapshotMiddleware
from aiofox.libs.downloadermiddlewares.stats import request_httprepr
from aiofox.libs.downloadermiddlewares.redirect import RedirectMiddleware
from aiofox.libs.downloadermiddlewares.useragent import UserAgentMiddleware
from aiofox.libs.httpcache import DummyPolicy, FileSystemCacheStorage, HttpCacheMiddleware
from aiofox.middleware import DownloaderMiddlewareManager
from aiofox.settings import Settings
from aiofox.spider import Spider
from aiofox.utils.headers import (
    delete_header, get_all, get_header, has_header, plain_headers, set_header)
from aiofox.utils.log import LogFormatter, logger


def setUpModule():
    LogFormatter.get_logger(logger, settings=Settings({'LOG_LEVEL': 'CRITICAL'}))


class _Spider(Spider):
    name = 'middlewares'

    async def parse(self, response):
        yield




class _StandIn:
    """A stand-in spider: hashable (the cookie jars are kept per spider), without hooks."""
    name = 'middlewares'


SPIDER = _StandIn()
HTML = {'Content-Type': 'text/html; charset=utf-8'}


def make_middleware(cls, **settings):
    """Build *cls* from *settings* the way the middleware manager does."""
    crawler = call_grace_instance(
        Crawler, _Spider, settings=Settings({'LOG_LEVEL': 'CRITICAL', **settings}))
    return crawler.DI.create_instance(cls, crawler.settings, crawler)


def response(url='http://example.com/', status=200, headers=None, body=b''):
    return TextResponse(url, status=status, headers=headers, body=body)


def html_response(url, body, **kwargs):
    return TextResponse(url, status=200, headers=dict(HTML), body=body, **kwargs)


def cookie_response(url, *set_cookies, **kwargs):
    """A response carrying one ``Set-Cookie`` header per argument."""
    return TextResponse(url, status=200, body=b'',
                        headers=httpx.Headers([('Set-Cookie', value) for value in set_cookies]),
                        **kwargs)


# -- header helpers ----------------------------------------------------------


def header_containers():
    """The same two headers, in every container Aiofox meets, with their ``Set-Cookie`` values."""
    return [
        ('dict, str keys', {'User-Agent': 'a/1', 'Set-Cookie': 'x=1'}, ['x=1']),
        ('dict, bytes keys', {b'User-Agent': b'a/1', b'Set-Cookie': b'x=1'}, ['x=1']),
        ('anti_header.Headers',
         AntiHeaders({'User-Agent': 'a/1', 'Set-Cookie': ['x=1', 'y=2']}), ['x=1', 'y=2']),
        ('httpx.Headers',
         httpx.Headers([('User-Agent', 'a/1'), ('Set-Cookie', 'x=1'), ('Set-Cookie', 'y=2')]),
         ['x=1', 'y=2']),
        ('multidict.CIMultiDict (aiohttp)',
         CIMultiDict([('User-Agent', 'a/1'), ('Set-Cookie', 'x=1'),
                              ('Set-Cookie', 'y=2')]),
         ['x=1', 'y=2']),
        # requests joins the repeated headers into one value
        ('requests.CaseInsensitiveDict',
         requests.structures.CaseInsensitiveDict(
             {'User-Agent': 'a/1', 'Set-Cookie': 'x=1, y=2'}),
         ['x=1, y=2']),
    ]


class TestHeaderHelpers(unittest.TestCase):

    def test_get_header_matches_names_regardless_of_case(self):
        for name, headers, _ in header_containers():
            with self.subTest(container=name):
                self.assertEqual(get_header(headers, 'user-AGENT'), 'a/1')
                # the last value, as every header container of the libraries does
                self.assertEqual(get_header(headers, 'Set-Cookie'), get_all(headers, 'Set-Cookie')[-1])
                self.assertIsNone(get_header(headers, 'X-Nope'))
                self.assertEqual(get_header(headers, 'X-Nope', 'default'), 'default')
        self.assertEqual(get_header(None, 'X-Nope'), None)

    def test_get_all_keeps_repeated_headers_apart(self):
        for name, headers, expected in header_containers():
            with self.subTest(container=name):
                self.assertEqual(get_all(headers, 'set-cookie'), expected)
        self.assertEqual(get_all(None, 'set-cookie'), [])

    def test_has_header(self):
        for name, headers, _ in header_containers():
            with self.subTest(container=name):
                self.assertTrue(has_header(headers, 'USER-AGENT'))
                self.assertFalse(has_header(headers, 'X-Nope'))
                self.assertTrue(has_header(headers, b'USER-AGENT'))

    def test_set_header_follows_the_container(self):
        for name, headers, _ in header_containers():
            with self.subTest(container=name):
                set_header(headers, 'X-New', 'v')
                self.assertEqual(get_header(headers, 'x-new'), 'v')
        # a plain dict takes the type of the keys it already holds; an empty one uses strings
        bytes_dict = {b'User-Agent': b'a/1'}
        set_header(bytes_dict, 'X-New', 'v')
        self.assertEqual(bytes_dict, {b'User-Agent': b'a/1', b'X-New': b'v'})
        empty = {}
        set_header(empty, 'X-New', 'v')
        self.assertEqual(empty, {'X-New': 'v'})

    def test_delete_header(self):
        for name, headers, _ in header_containers():
            with self.subTest(container=name):
                delete_header(headers, 'user-agent')
                self.assertFalse(has_header(headers, 'User-Agent'))
                self.assertTrue(has_header(headers, 'Set-Cookie'))
                delete_header(headers, b'SET-COOKIE')
                self.assertFalse(has_header(headers, 'Set-Cookie'))

    def test_a_bytes_name_finds_the_header_too(self):
        # a key taken out of a dict of bytes keys is bytes itself
        for name, headers, set_cookie in header_containers():
            with self.subTest(container=name):
                self.assertEqual(get_all(headers, b'User-Agent'), ['a/1'])
                # names come back as the container spells them (httpx lowercases them)
                self.assertEqual(
                    {name.lower(): value for name, value in plain_headers(headers).items()},
                    {b'user-agent': b'a/1', b'set-cookie': ', '.join(set_cookie).encode()})

    def test_a_name_no_container_holds(self):
        for name, headers, _ in header_containers():
            with self.subTest(container=name):
                self.assertEqual(get_all(headers, b'X-Missing'), [])
                self.assertEqual(get_header(headers, 'X-Missing', 'default'), 'default')


# -- opt-in ------------------------------------------------------------------


HELPER_MIDDLEWARES = (DefaultHeadersMiddleware, UserAgentMiddleware, RedirectMiddleware,
                      CookiesMiddleware, HttpErrorMiddleware, HttpCacheMiddleware,
                      HybridRoutingMiddleware, AutoThrottleMiddleware, BanDetectionMiddleware,
                      VerboseLoggingMiddleware, SnapshotMiddleware, ProxyPoolMiddleware)
EVERYTHING_ON = {'DEFAULT_HEADERS': {'X-A': '1'}, 'USER_AGENT': 'a/1', 'REDIRECT_ENABLED': True,
                 'COOKIES_ENABLED': True, 'HTTPERROR_ENABLED': True, 'HTTPCACHE_ENABLED': True,
                 'AUTO_BROWSER_ENABLED': True, 'AUTOTHROTTLE_ENABLED': True,
                 'BAN_DETECTION_ENABLED': True, 'VERBOSE_LOGGING': True,
                 'SNAPSHOT_DIR': os.path.join(tempfile.gettempdir(), 'aiofox-everything-on'),
                 'PROXY_POOL_ENABLED': True, 'PROXY_LIST': ['127.0.0.1:9']}


def enabled_middlewares(**settings):
    crawler = call_grace_instance(
        Crawler, _Spider, settings=Settings({'LOG_LEVEL': 'CRITICAL', **settings}))
    manager = call_grace_instance(DownloaderMiddlewareManager, only_instance=True).from_crawler(crawler)
    # every instance is a dynamic subclass: the base class is the middleware's own
    return [middleware.__class__.__bases__[0].__name__ for middleware in manager.middlewares]


class TestOptIn(unittest.IsolatedAsyncioTestCase):

    def test_every_helper_middleware_stays_out_of_the_way_by_default(self):
        for cls in HELPER_MIDDLEWARES:
            with self.subTest(middleware=cls.__name__), self.assertRaises(NotConfigured) as caught:
                make_middleware(cls)
            # without a message: the manager only warns about the ones that explain themselves
            self.assertEqual(caught.exception.args, ())

    def test_the_manager_only_enables_the_always_on_ones(self):
        self.assertEqual(enabled_middlewares(), ['AdaptiveConcurrencyMiddleware',
                                                 'RetryMiddleware', 'MetricsMiddleware', 'DownloaderStats'])

    def test_turned_on_by_their_settings(self):
        # in process_request order: the helpers wrap the retry middleware
        self.assertEqual(enabled_middlewares(**EVERYTHING_ON), [
            'HttpErrorMiddleware', 'UserAgentMiddleware', 'AdaptiveConcurrencyMiddleware',
            'DefaultHeadersMiddleware', 'RetryMiddleware', 'RedirectMiddleware',
            'CookiesMiddleware', 'HttpCacheMiddleware', 'ProxyPoolMiddleware',
            'HybridRoutingMiddleware', 'AutoThrottleMiddleware', 'BanDetectionMiddleware',
            'MetricsMiddleware', 'DownloaderStats', 'VerboseLoggingMiddleware', 'SnapshotMiddleware'])

    def test_the_metrics_can_be_turned_off(self):
        self.assertEqual(enabled_middlewares(METRICS_ENABLED=False), ['AdaptiveConcurrencyMiddleware',
                                                                     'RetryMiddleware', 'DownloaderStats'])


# -- request headers ---------------------------------------------------------


class TestDefaultHeaders(unittest.IsolatedAsyncioTestCase):

    async def test_missing_headers_are_added_and_existing_ones_kept(self):
        middleware = make_middleware(DefaultHeadersMiddleware, DEFAULT_HEADERS={
            'User-Agent': 'a/1', 'Accept': 'text/html'})
        request = Request('http://example.com/', headers={'accept': 'application/json'})
        await middleware.process_request(request, SPIDER)
        self.assertEqual(get_header(request.headers, 'Accept'), 'application/json')
        self.assertEqual(get_header(request.headers, 'User-Agent'), 'a/1')

    async def test_a_list_value_is_picked_once_per_domain(self):
        middleware = make_middleware(DefaultHeadersMiddleware, DEFAULT_HEADERS={
            'Accept-Language': ['en', 'zh']})
        first, second, other = (Request('http://a.example/1'), Request('http://a.example/2'),
                                Request('http://b.example/1'))
        with patch('aiofox.libs.downloadermiddlewares._utils.random.choice',
                   side_effect=['en', 'zh']) as choice:
            for request in (first, second, other):
                await middleware.process_request(request, SPIDER)
        self.assertEqual(choice.call_count, 2)
        self.assertEqual(get_header(first.headers, 'Accept-Language'), 'en')
        self.assertEqual(get_header(second.headers, 'Accept-Language'), 'en')
        self.assertEqual(get_header(other.headers, 'Accept-Language'), 'zh')

    async def test_a_download_slot_can_be_chosen(self):
        middleware = make_middleware(DefaultHeadersMiddleware, DEFAULT_HEADERS={'X-Id': ['a', 'b']})
        first = Request('http://example.com/1', meta={'download_slot': 'one'})
        second = Request('http://example.com/2', meta={'download_slot': 'two'})
        with patch('aiofox.libs.downloadermiddlewares._utils.random.choice', side_effect=['a', 'b']):
            await middleware.process_request(first, SPIDER)
            await middleware.process_request(second, SPIDER)
        self.assertEqual(get_header(first.headers, 'X-Id'), 'a')
        self.assertEqual(get_header(second.headers, 'X-Id'), 'b')

    async def test_a_callable_value(self):
        middleware = make_middleware(DefaultHeadersMiddleware, DEFAULT_HEADERS={
            'X-Path': lambda request, spider: request.url.rsplit('/', 1)[-1]})

        async def pick(request, spider):
            return 'from-a-coroutine'

        middleware.headers['X-Async'] = pick
        request = Request('http://example.com/page')
        await middleware.process_request(request, SPIDER)
        self.assertEqual(get_header(request.headers, 'X-Path'), 'page')
        self.assertEqual(get_header(request.headers, 'X-Async'), 'from-a-coroutine')


class TestUserAgent(unittest.IsolatedAsyncioTestCase):

    async def test_one_user_agent_everywhere(self):
        middleware = make_middleware(UserAgentMiddleware, USER_AGENT='aiofox-test/1')
        for url in ('http://a.example/', 'http://b.example/'):
            request = Request(url)
            await middleware.process_request(request, SPIDER)
            self.assertEqual(get_header(request.headers, 'User-Agent'), 'aiofox-test/1')

    async def test_one_of_a_list_per_domain(self):
        middleware = make_middleware(UserAgentMiddleware, USER_AGENT=['chrome/1', 'firefox/2'])
        first, second, other = (Request('http://a.example/1'), Request('http://a.example/2'),
                                Request('http://b.example/1'))
        with patch('aiofox.libs.downloadermiddlewares._utils.random.choice',
                   side_effect=['chrome/1', 'firefox/2']):
            for request in (first, second, other):
                await middleware.process_request(request, SPIDER)
        self.assertEqual(get_header(first.headers, 'User-Agent'), 'chrome/1')
        self.assertEqual(get_header(second.headers, 'User-Agent'), 'chrome/1')
        self.assertEqual(get_header(other.headers, 'User-Agent'), 'firefox/2')

    async def test_a_callable_user_agent(self):
        def pick(request, spider):
            return f'aiofox/{spider.name}'

        middleware = make_middleware(UserAgentMiddleware, USER_AGENT=pick)
        request = Request('http://example.com/')
        await middleware.process_request(request, SPIDER)
        self.assertEqual(get_header(request.headers, 'User-Agent'), 'aiofox/middlewares')

        async def pick_later(request, spider):
            return 'aiofox/async'

        middleware.user_agent = pick_later
        request = Request('http://example.com/')
        await middleware.process_request(request, SPIDER)
        self.assertEqual(get_header(request.headers, 'User-Agent'), 'aiofox/async')

    async def test_a_user_agent_already_in_the_request_is_kept(self):
        middleware = make_middleware(UserAgentMiddleware, USER_AGENT='aiofox-test/1')
        request = Request('http://example.com/', headers={'user-agent': 'mine/1'})
        await middleware.process_request(request, SPIDER)
        self.assertEqual(get_header(request.headers, 'User-Agent'), 'mine/1')

    async def test_an_anti_header_container_keeps_its_conventions(self):
        middleware = make_middleware(UserAgentMiddleware, USER_AGENT='aiofox-test/1')
        request = Request('http://example.com/', headers=AntiHeaders({'X-Other': '1'}))
        await middleware.process_request(request, SPIDER)
        self.assertEqual(request.headers.getlist('User-Agent'), [b'aiofox-test/1'])


# -- redirects ---------------------------------------------------------------


def redirect(status=302, location='/ok'):
    return TextResponse('http://example.com/start', status=status,
                        headers={'Location': location}, body=b'')


class TestRedirect(unittest.IsolatedAsyncioTestCase):

    def middleware(self, **settings):
        return make_middleware(RedirectMiddleware, REDIRECT_ENABLED=True, **settings)

    async def test_the_engine_gets_to_see_the_redirects(self):
        middleware = self.middleware()
        request = Request('http://example.com/start')
        await middleware.process_request(request, SPIDER)
        self.assertIs(request.meta['allow_redirects'], False)

    async def test_a_request_that_opts_out_is_left_to_the_http_library(self):
        middleware = self.middleware()
        plain = Request('http://example.com/start', meta={'dont_redirect': True})
        await middleware.process_request(plain, SPIDER)
        self.assertNotIn('allow_redirects', plain.meta)
        answer = redirect()
        self.assertIs(await middleware.process_response(plain, answer, SPIDER), answer)

    async def test_browser_requests_follow_their_redirects_themselves(self):
        middleware = self.middleware()
        browser = Request('http://example.com/start', meta={'playwright': True})
        await middleware.process_request(browser, SPIDER)
        self.assertNotIn('allow_redirects', browser.meta)

    async def test_a_redirect_becomes_a_new_request(self):
        middleware = self.middleware()
        def callback(redirect_response):
            return redirect_response

        request = Request('http://example.com/start', callback=callback, headers={'User-Agent': 'a/1'})
        redirected = await middleware.process_response(
            request, redirect(301, 'http://example.com/final?x=1'), SPIDER)
        self.assertIsInstance(redirected, Request)
        self.assertEqual(redirected.url, 'http://example.com/final?x=1')
        self.assertEqual(redirected.callback, callback)
        self.assertEqual(get_header(redirected.headers, 'User-Agent'), 'a/1')
        self.assertEqual(redirected.meta['redirect_urls'], ['http://example.com/start'])
        self.assertEqual(redirected.meta['redirect_times'], 1)
        self.assertEqual(redirected.flags, ['redirected', 'redirected_301'])
        # the original request is not touched
        self.assertNotIn('redirect_times', request.meta)
        self.assertEqual(request.flags, [])
        self.assertEqual(middleware.stats.get_value('redirect/count'), 1)
        self.assertEqual(middleware.stats.get_value('redirect/status_code_count/301'), 1)

    async def test_a_post_becomes_a_get_after_301_302_and_303(self):
        for status in (301, 302, 303):
            with self.subTest(status=status):
                middleware = self.middleware()
                request = Request('http://example.com/start', method='POST', body=b'a=1', headers={
                    'Content-Type': 'application/x-www-form-urlencoded', 'Content-Length': '3',
                    'X-Keep': 'yes'})
                redirected = await middleware.process_response(request, redirect(status), SPIDER)
                self.assertEqual(redirected.method, 'GET')
                self.assertIsNone(redirected.body)
                self.assertFalse(has_header(redirected.headers, 'Content-Type'))
                self.assertFalse(has_header(redirected.headers, 'Content-Length'))
                self.assertEqual(get_header(redirected.headers, 'X-Keep'), 'yes')
                # the original keeps everything, its headers included
                self.assertEqual((request.method, request.body), ('POST', b'a=1'))
                self.assertEqual(get_header(request.headers, 'Content-Type'),
                                 'application/x-www-form-urlencoded')

    async def test_a_post_is_replayed_after_307_and_308(self):
        for status in (307, 308):
            with self.subTest(status=status):
                middleware = self.middleware()
                request = Request('http://example.com/start', method='POST', body=b'a=1')
                redirected = await middleware.process_response(request, redirect(status), SPIDER)
                self.assertEqual((redirected.method, redirected.body), ('POST', b'a=1'))

    async def test_locations_are_joined_with_the_request_url(self):
        middleware = self.middleware()
        request = Request('http://example.com/dir/start')
        redirected = await middleware.process_response(request, redirect(302, 'final'), SPIDER)
        self.assertEqual(redirected.url, 'http://example.com/dir/final')
        redirected = await middleware.process_response(
            request, redirect(302, 'https://other.example/x'), SPIDER)
        self.assertEqual(redirected.url, 'https://other.example/x')

    async def test_credentials_do_not_follow_a_redirect_to_another_site(self):
        middleware = self.middleware()
        request = Request('http://example.com/start', headers={
            'Cookie': 'sid=1', 'Authorization': 'Bearer x', 'X-Keep': 'yes'})
        elsewhere = await middleware.process_response(
            request, redirect(302, 'https://other.example/x'), SPIDER)
        self.assertFalse(has_header(elsewhere.headers, 'Cookie'))
        self.assertFalse(has_header(elsewhere.headers, 'Authorization'))
        self.assertEqual(get_header(elsewhere.headers, 'X-Keep'), 'yes')
        same_site = await middleware.process_response(request, redirect(302, '/x'), SPIDER)
        self.assertEqual(get_header(same_site.headers, 'Cookie'), 'sid=1')
        self.assertEqual(get_header(same_site.headers, 'Authorization'), 'Bearer x')

    async def test_a_chain_is_counted_and_stopped(self):
        middleware = self.middleware(REDIRECT_MAX_TIMES=2)
        first = Request('http://example.com/1')
        second = await middleware.process_response(first, redirect(302, '/2'), SPIDER)
        third = await middleware.process_response(second, redirect(302, '/3'), SPIDER)
        self.assertEqual(third.meta['redirect_times'], 2)
        self.assertEqual(third.meta['redirect_urls'], ['http://example.com/1', 'http://example.com/2'])
        # the third redirect is one too many: the response is left to the spider
        stop = redirect(302, '/4')
        self.assertIs(await middleware.process_response(third, stop, SPIDER), stop)
        self.assertEqual(middleware.stats.get_value('redirect/count'), 2)
        self.assertEqual(middleware.stats.get_value('redirect/max_reached'), 1)

    async def test_what_is_not_followed(self):
        middleware = self.middleware()
        request = Request('http://example.com/start')
        for answer in (response(status=200), redirect(302, location='')):
            self.assertIs(await middleware.process_response(request, answer, SPIDER), answer)
        for location in ('ftp://example.com/file', 'javascript:alert(1)'):
            answer = redirect(302, location)
            self.assertIs(await middleware.process_response(request, answer, SPIDER), answer)
        self.assertEqual(middleware.stats.get_value('redirect/unsupported_scheme'), 2)
        self.assertEqual(middleware.stats.get_value('redirect/count', 0), 0)


# -- status codes ------------------------------------------------------------


class TestHttpError(unittest.IsolatedAsyncioTestCase):

    async def test_successful_responses_go_through(self):
        middleware = make_middleware(HttpErrorMiddleware, HTTPERROR_ENABLED=True)
        for status in (200, 201, 204, 299):
            ok = response(status=status)
            self.assertIs(await middleware.process_response(
                Request('http://example.com/'), ok, SPIDER), ok)

    async def test_an_error_status_raises_http_error(self):
        middleware = make_middleware(HttpErrorMiddleware, HTTPERROR_ENABLED=True)
        not_found = response(status=404)
        with self.assertRaises(HttpError) as caught:
            await middleware.process_response(Request('http://example.com/'), not_found, SPIDER)
        self.assertIs(caught.exception.response, not_found)
        self.assertEqual(middleware.stats.get_value('httperror/ignore/404'), 1)

    async def test_an_error_status_may_be_allowed(self):
        middleware = make_middleware(HttpErrorMiddleware, HTTPERROR_ENABLED=True,
                                     HTTPERROR_ALLOWED_CODES=[404])
        cases = [
            (SPIDER, Request('http://example.com/'), response(status=404)),       # by the setting
            (SimpleNamespace(handle_httpstatus_list=[429]), Request('http://example.com/'),
             response(status=429)),                                              # by the spider
            (SPIDER, Request('http://example.com/', meta={'handle_httpstatus_list': [500]}),
             response(status=500)),                                              # by the request
            (SPIDER, Request('http://example.com/', meta={'handle_httpstatus_all': True}),
             response(status=503)),                                              # whatever the status
        ]
        for spider, request, allowed in cases:
            with self.subTest(status=allowed.status):
                self.assertIs(await middleware.process_response(request, allowed, spider), allowed)


# -- cookies -----------------------------------------------------------------


class TestCookies(unittest.IsolatedAsyncioTestCase):

    def middleware(self, **settings):
        return make_middleware(CookiesMiddleware, COOKIES_ENABLED=True, **settings)

    async def test_cookies_are_sent_back_to_the_site_that_set_them(self):
        middleware = self.middleware()
        await middleware.process_response(
            Request('http://example.com/login'),
            cookie_response('http://example.com/login', 'sid=abc; Path=/', 'theme=dark; Path=/'), SPIDER)
        request = Request('http://example.com/page')
        await middleware.process_request(request, SPIDER)
        self.assertIn('sid=abc', get_header(request.headers, 'Cookie'))
        self.assertIn('theme=dark', get_header(request.headers, 'Cookie'))
        # the complete header is in the request: nothing is left for the HTTP library to add
        self.assertEqual(request.cookies, {})

    async def test_cookies_stay_on_their_domain(self):
        middleware = self.middleware()
        await middleware.process_response(
            Request('http://example.com/'), cookie_response('http://example.com/', 'sid=abc; Path=/'),
            SPIDER)
        request = Request('http://other.example/page')
        await middleware.process_request(request, SPIDER)
        self.assertFalse(has_header(request.headers, 'Cookie'))

    async def test_expired_cookies_are_not_sent(self):
        middleware = self.middleware()
        await middleware.process_response(Request('http://example.com/'), cookie_response(
            'http://example.com/', 'sid=abc; Path=/; Expires=Wed, 21 Oct 2015 07:28:00 GMT',
            'kept=1; Path=/'), SPIDER)
        request = Request('http://example.com/page')
        await middleware.process_request(request, SPIDER)
        self.assertEqual(get_header(request.headers, 'Cookie'), 'kept=1')

    async def test_the_cookies_of_a_request_are_sent_once(self):
        middleware = self.middleware()
        request = Request('http://example.com/', cookies={'once': '1'})
        await middleware.process_request(request, SPIDER)
        self.assertEqual(get_header(request.headers, 'Cookie'), 'once=1')
        self.assertEqual(request.cookies, {})
        later = Request('http://example.com/other')
        await middleware.process_request(later, SPIDER)
        self.assertFalse(has_header(later.headers, 'Cookie'))

    async def test_a_cookie_header_written_by_hand_is_completed(self):
        middleware = self.middleware()
        await middleware.process_response(
            Request('http://example.com/'), cookie_response('http://example.com/', 'sid=abc; Path=/'),
            SPIDER)
        request = Request('http://example.com/', headers={'Cookie': 'manual=1'})
        await middleware.process_request(request, SPIDER)
        self.assertEqual(get_header(request.headers, 'Cookie'), 'manual=1; sid=abc')

    async def test_what_the_site_set_since_wins_on_a_request_that_comes_back(self):
        # a redirect or a retry builds its request out of the one that went before, with the
        # header the middleware wrote on it: the cookies in it are a moment old
        middleware = self.middleware()
        await middleware.process_response(
            Request('http://example.com/'), cookie_response('http://example.com/', 'sid=old; Path=/'),
            SPIDER)
        login = Request('http://example.com/login', headers={'Cookie': 'manual=1'}, method='POST')
        await middleware.process_request(login, SPIDER)
        self.assertEqual(get_header(login.headers, 'Cookie'), 'manual=1; sid=old')
        await middleware.process_response(
            login, cookie_response(login.url, 'sid=new; Path=/'), SPIDER)
        # as the redirect middleware builds it: the same headers and meta, another URL
        again = login.replace(url='http://example.com/', method='GET')
        await middleware.process_request(again, SPIDER)
        # the session the site set with its redirect, the cookie written by hand still there
        self.assertEqual(get_header(again.headers, 'Cookie'), 'manual=1; sid=new')
        once_more = again.replace(url='http://example.com/page')
        await middleware.process_request(once_more, SPIDER)
        self.assertEqual(get_header(once_more.headers, 'Cookie'), 'manual=1; sid=new')
        # a header changed on the way is taken as it comes
        changed = again.replace(url='http://example.com/other')
        changed.headers['Cookie'] = 'manual=2'
        await middleware.process_request(changed, SPIDER)
        self.assertEqual(get_header(changed.headers, 'Cookie'), 'manual=2; sid=new')

    async def test_the_cookies_set_on_a_redirect_the_library_followed_are_kept(self):
        # without the redirect middleware the HTTP library follows the redirect itself and
        # hands over the response at its end alone: the 302 that set the session is in its history
        middleware = self.middleware()
        final = cookie_response('http://example.com/', 'last=1; Path=/')
        final._response = SimpleNamespace(history=[
            TextResponse('http://example.com/login', status=302, body=b'', headers=httpx.Headers(
                [('Set-Cookie', 'sid=abc; Path=/')])),
            TextResponse('http://other.example/mirror', status=302, body=b'', headers=httpx.Headers(
                [('Set-Cookie', 'there=1; Path=/')])),
        ])
        await middleware.process_response(Request('http://example.com/login'), final, SPIDER)
        request = Request('http://example.com/page')
        await middleware.process_request(request, SPIDER)
        self.assertEqual(get_header(request.headers, 'Cookie'), 'sid=abc; last=1')
        # what a hop on another host set stays on that host
        elsewhere = Request('http://other.example/page')
        await middleware.process_request(elsewhere, SPIDER)
        self.assertEqual(get_header(elsewhere.headers, 'Cookie'), 'there=1')
        # a response without a library behind it (a browser page, a cached one) has no hops
        await middleware.process_response(
            Request('http://example.com/'), cookie_response('http://example.com/', 'plain=1; Path=/'), SPIDER)
        request = Request('http://example.com/page')
        await middleware.process_request(request, SPIDER)
        self.assertEqual(get_header(request.headers, 'Cookie'), 'sid=abc; last=1; plain=1')

    async def test_dont_merge_cookies_leaves_the_request_to_the_http_library(self):
        middleware = self.middleware()
        request = Request('http://example.com/', cookies={'once': '1'},
                          meta={'dont_merge_cookies': True})
        await middleware.process_request(request, SPIDER)
        self.assertFalse(has_header(request.headers, 'Cookie'))
        self.assertEqual(request.cookies, {'once': '1'})
        await middleware.process_response(
            request, cookie_response('http://example.com/', 'sid=abc; Path=/'), SPIDER)
        self.assertEqual(len(middleware.jars), 0)

    async def test_cookiejar_names_keep_jars_apart(self):
        middleware = self.middleware()
        alice = Request('http://example.com/', meta={'cookiejar': 'alice'})
        await middleware.process_response(alice, cookie_response(alice.url, 'sid=alice; Path=/'), SPIDER)
        bob = Request('http://example.com/', meta={'cookiejar': 'bob'})
        await middleware.process_request(bob, SPIDER)
        self.assertFalse(has_header(bob.headers, 'Cookie'))
        alice = Request('http://example.com/', meta={'cookiejar': 'alice'})
        await middleware.process_request(alice, SPIDER)
        self.assertEqual(get_header(alice.headers, 'Cookie'), 'sid=alice')

    async def test_browser_requests_keep_their_own_cookies(self):
        middleware = self.middleware()
        request = Request('http://example.com/', meta={'playwright': True}, cookies={'once': '1'})
        await middleware.process_request(request, SPIDER)
        self.assertEqual(request.cookies, {'once': '1'})
        await middleware.process_response(
            request, cookie_response(request.url, 'sid=abc; Path=/'), SPIDER)
        self.assertEqual(len(middleware.jars), 0)

    async def test_joined_set_cookie_headers_are_read_as_several(self):
        middleware = self.middleware()
        # what a library that joins the repeated headers hands over (requests does)
        joined = TextResponse('http://example.com/', status=200, body=b'',
                              headers={'Set-Cookie': 'a=1; Path=/, b=2; Path=/'})
        await middleware.process_response(Request('http://example.com/'), joined, SPIDER)
        request = Request('http://example.com/page')
        await middleware.process_request(request, SPIDER)
        self.assertIn('a=1', get_header(request.headers, 'Cookie'))
        self.assertIn('b=2', get_header(request.headers, 'Cookie'))


# -- automatic routing -------------------------------------------------------


class TestHybridRouting(unittest.IsolatedAsyncioTestCase):

    def middleware(self, **settings):
        return make_middleware(HybridRoutingMiddleware, AUTO_BROWSER_ENABLED=True, **settings)

    async def test_a_url_pattern_routes_to_the_browser(self):
        middleware = self.middleware(AUTO_BROWSER_URL_PATTERNS=[r'/js/'])
        request = Request('http://example.com/js/page')
        routed = await middleware.process_response(request, html_response(request.url, b''), SPIDER)
        self.assertIsInstance(routed, Request)
        self.assertIs(routed.meta['playwright'], True)
        self.assertEqual(routed.meta['auto_routed'], 'url_pattern')
        # the plain HTTP request has the same fingerprint: the dupefilter must let it through
        self.assertTrue(routed.dont_filter)
        # the request it comes from is unchanged
        self.assertNotIn('playwright', request.meta)
        plain = Request('http://example.com/plain')
        answer = html_response(plain.url, b'')
        self.assertIs(await middleware.process_response(plain, answer, SPIDER), answer)

    async def test_a_status_code_routes_to_the_browser(self):
        middleware = self.middleware(AUTO_BROWSER_STATUS_CODES=[403, 401])
        request = Request('http://example.com/')
        routed = await middleware.process_response(request, response(request.url, status=403), SPIDER)
        self.assertEqual(routed.meta['auto_routed'], 'status_code')
        self.assertEqual(middleware.stats.get_value('hybrid/routed'), 1)
        self.assertEqual(middleware.stats.get_value('hybrid/routed/status_code'), 1)

    async def test_a_page_missing_the_expected_markup_is_routed(self):
        middleware = self.middleware(AUTO_BROWSER_MISSING_SELECTORS=['div.quote', 'li.next'])
        request = Request('http://example.com/')
        empty = html_response(request.url, b'<html><body><div id="app"></div></body></html>')
        routed = await middleware.process_response(request, empty, SPIDER)
        self.assertEqual(routed.meta['auto_routed'], 'missing_selectors')
        # one of the expected selectors is enough to stay with plain HTTP
        partial = html_response(request.url, b'<html><body><div class="quote"></div></body></html>')
        self.assertIs(await middleware.process_response(
            Request('http://example.com/'), partial, SPIDER), partial)

    async def test_only_html_is_examined_for_markup(self):
        middleware = self.middleware(AUTO_BROWSER_MISSING_SELECTORS=['.rendered'])
        for content_type in ('application/json', 'application/octet-stream'):
            answer = response('http://example.com/', headers={'Content-Type': content_type}, body=b'{}')
            with self.subTest(content_type=content_type):
                self.assertIs(await middleware.process_response(
                    Request('http://example.com/'), answer, SPIDER), answer)

    async def test_the_spider_decides(self):
        middleware = self.middleware()

        class Deciding(Spider):
            name = 'deciding'

            async def needs_browser(self, spider_response):
                return b'empty' in spider_response.body

        class Staying(Spider):
            name = 'staying'

            def needs_browser(self, spider_response):
                return False

        request = Request('http://example.com/')
        routed = await middleware.process_response(
            request, html_response(request.url, b'it is empty'), Deciding())
        self.assertEqual(routed.meta['auto_routed'], 'spider')
        answer = html_response(request.url, b'it is empty')
        self.assertIs(await middleware.process_response(
            Request('http://example.com/'), answer, Staying()), answer)

    async def test_what_is_not_routed(self):
        middleware = self.middleware(AUTO_BROWSER_MISSING_SELECTORS=['.rendered'])
        url = 'http://example.com/'
        browser = Request(url, meta={'playwright': True})
        once = Request(url, meta={'auto_routed': 'spider'})
        cached = html_response(url, b'')
        cached.flags.append('cached')
        for request, answer in ((browser, html_response(url, b'')),
                                (once, html_response(url, b'')),
                                (Request(url), cached)):
            with self.subTest(meta=request.meta, flags=answer.flags):
                self.assertIs(await middleware.process_response(request, answer, SPIDER), answer)


# -- HTTP cache --------------------------------------------------------------

PAGE = b'<html><body>caf\xc3\xa9</body></html>'


class NeverStorePolicy(DummyPolicy):
    def should_cache_response(self, response, request):
        return False


class CountingStorage(FileSystemCacheStorage):
    """A storage that keeps nothing, to show the storage can be replaced."""

    def __init__(self, settings):
        super().__init__(settings)
        self.stored = 0

    def retrieve_response(self, spider, key):
        return None

    def store_response(self, spider, key, response):
        self.stored += 1


class TestHttpCache(unittest.IsolatedAsyncioTestCase):

    def setUp(self):
        self.cache_dir = os.path.join(tempfile.mkdtemp(), 'cache')

    def middleware(self, **settings):
        return make_middleware(HttpCacheMiddleware, HTTPCACHE_ENABLED=True,
                               HTTPCACHE_DIR=self.cache_dir, **settings)

    def stored_entry(self, request):
        """(path, stored entry) of the response cached for *request*."""
        key = HttpCacheMiddleware._cache_key(request)
        path = os.path.join(self.cache_dir, SPIDER.name, key[:2], key[2:])
        with open(path, 'rb') as f:
            return path, pickle.load(f)

    async def test_a_response_is_stored_then_served_from_the_cache(self):
        middleware = self.middleware()
        request = Request('http://example.com/page')
        self.assertIsNone(await middleware.process_request(request, SPIDER))  # nothing stored yet

        page = html_response(request.url, PAGE, flags=['playwright'])
        self.assertIs(await middleware.process_response(request, page, SPIDER), page)

        again = Request('http://example.com/page')
        cached = await middleware.process_request(again, SPIDER)
        self.assertIsInstance(cached, TextResponse)
        self.assertEqual(cached.status, 200)
        self.assertEqual(cached.body, PAGE)
        self.assertEqual(cached.text, '<html><body>caf\xe9</body></html>')
        self.assertEqual(get_header(cached.headers, 'Content-Type'), HTML['Content-Type'])
        self.assertEqual(cached.flags, ['playwright', 'cached', 'fresh'])
        self.assertLessEqual(time.time() - cached.cached_at, 5)
        # the cached response is not stored a second time
        self.assertIs(await middleware.process_response(again, cached, SPIDER), cached)
        for key, value in (('httpcache/miss', 1), ('httpcache/store', 1), ('httpcache/hit', 1)):
            self.assertEqual(middleware.stats.get_value(key), value, key)

    async def test_a_cached_json_response_parses(self):
        middleware = self.middleware()
        request = Request('http://example.com/api')
        await middleware.process_response(request, response(
            request.url, headers=httpx.Headers({'Content-Type': 'application/json'}),
            body=b'{"message": "late data"}'), SPIDER)
        cached = await middleware.process_request(Request('http://example.com/api'), SPIDER)
        # no HTTP library stands behind a cached response: the body is parsed here
        self.assertEqual(await cached.json, {'message': 'late data'})

    async def test_the_cache_key_follows_the_request(self):
        middleware = self.middleware()
        url = 'http://example.com/page'
        await middleware.process_response(Request(url), html_response(url, b''), SPIDER)
        # the same URL asked another way, or rendered in the browser, is another response
        others = (Request(url, method='POST', body=b''), Request(url + '?page=2'),
                  Request(url, meta={'playwright': True}))
        for request in others:
            with self.subTest(request=request):
                self.assertIsNone(await middleware.process_request(request, SPIDER))
        # while an equal request finds it
        self.assertIsInstance(await middleware.process_request(Request(url), SPIDER), TextResponse)

    async def test_the_cache_key_can_be_chosen(self):
        middleware = self.middleware()
        by_name = Request('http://example.com/a', meta={'cache_key': 'first'})
        await middleware.process_response(by_name, html_response(by_name.url, b'A'), SPIDER)
        # the same key answers for other URLs too
        for request in (Request('http://example.com/b', meta={'cache_key': 'first'}),
                        Request('http://example.com/c', meta={'cache_key': lambda request: 'first'})):
            with self.subTest(url=request.url):
                self.assertEqual((await middleware.process_request(request, SPIDER)).body, b'A')

    async def test_what_is_not_cached(self):
        middleware = self.middleware()
        never = Request('http://example.com/never', meta={'dont_cache': True})
        self.assertIsNone(await middleware.process_request(never, SPIDER))
        await middleware.process_response(never, html_response(never.url, b''), SPIDER)
        flagged = Request('http://example.com/flagged')
        await middleware.process_response(flagged, html_response(flagged.url, b'', flags=['dont_cache']),
                                           SPIDER)
        failing = Request('http://example.com/fail')
        await middleware.process_response(failing, response(failing.url, status=503), SPIDER)
        # a 404 is not in HTTPCACHE_IGNORE_HTTP_CODES: it is stored like any response
        missing = Request('http://example.com/missing')
        await middleware.process_response(missing, response(missing.url, status=404), SPIDER)
        self.assertEqual(middleware.stats.get_value('httpcache/store'), 1)
        self.assertEqual(middleware.stats.get_value('httpcache/uncacheable'), 3)
        for request in (never, flagged, failing):
            with self.subTest(url=request.url):
                self.assertIsNone(await middleware.process_request(request, SPIDER))
        self.assertEqual((await middleware.process_request(missing, SPIDER)).status, 404)

    async def test_an_expired_response_is_downloaded_again(self):
        middleware = self.middleware(HTTPCACHE_EXPIRATION_SECS=60)
        request = Request('http://example.com/page')
        await middleware.process_response(request, html_response(request.url, b'old'), SPIDER)
        path, entry = self.stored_entry(request)
        entry['created'] = time.time() - 3600
        with open(path, 'wb') as f:
            pickle.dump(entry, f)
        self.assertIsNone(await middleware.process_request(Request(request.url), SPIDER))
        self.assertEqual(middleware.stats.get_value('httpcache/stale'), 1)

    async def test_a_post_is_not_cached(self):
        middleware = self.middleware()
        post = Request('http://example.com/', method='POST', body=b'a=1')
        self.assertIsNone(await middleware.process_request(post, SPIDER))
        answer = response(post.url)
        self.assertIs(await middleware.process_response(post, answer, SPIDER), answer)
        self.assertEqual(middleware.stats.get_value('httpcache/store', 0), 0)

    async def test_policy_and_storage_are_replaceable(self):
        middleware = self.middleware(HTTPCACHE_POLICY=f'{__name__}.NeverStorePolicy',
                                     HTTPCACHE_STORAGE=f'{__name__}.CountingStorage')
        request = Request('http://example.com/')
        self.assertIsNone(await middleware.process_request(request, SPIDER))
        answer = html_response(request.url, b'')
        self.assertIs(await middleware.process_response(request, answer, SPIDER), answer)
        self.assertEqual(middleware.storage.stored, 0)
        self.assertEqual(middleware.stats.get_value('httpcache/uncacheable'), 1)


# -- errors of the HTTP libraries --------------------------------------------


class TestDownloadErrorMapping(unittest.TestCase):

    def test_timeouts(self):
        for exc in (asyncio.TimeoutError(), httpx.TimeoutException('slow'), httpx.ConnectTimeout('slow'),
                    httpx.ReadTimeout('slow'), requests.Timeout('slow'), requests.ConnectTimeout('slow'),
                    requests.ReadTimeout('slow'), aiohttp.ServerTimeoutError(MagicMock())):
            with self.subTest(error=type(exc).__name__):
                self.assertIsInstance(translate_exception(exc), aiofox_exceptions.TimeoutError)

    def test_network_failures(self):
        for exc in (httpx.RequestError('refused'), httpx.ConnectError('refused'),
                    requests.ConnectionError('refused'), aiohttp.ClientConnectionError('refused'),
                    ConnectionResetError('reset'), OSError('socket closed')):
            with self.subTest(error=type(exc).__name__):
                self.assertIsInstance(translate_exception(exc), aiofox_exceptions.ConnectionError)

    def test_every_other_failure_is_a_download_error(self):
        for exc in (httpx.TooManyRedirects('loop'), requests.exceptions.InvalidURL('bad'),
                    aiohttp.ClientError('odd'), ValueError('bug')):
            with self.subTest(error=type(exc).__name__):
                self.assertIsInstance(translate_exception(exc), aiofox_exceptions.DownloadError)

    def test_download_errors_are_returned_as_they_are(self):
        error = aiofox_exceptions.TimeoutError('already an aiofox error')
        self.assertIs(translate_exception(error), error)

    def test_raising_logs_once_per_failure(self):
        cases = ((httpx.ReadTimeout('slow'), aiofox_exceptions.TimeoutError, 'warning'),
                 (httpx.ConnectError('refused'), aiofox_exceptions.ConnectionError, 'warning'),
                 (requests.ConnectionError('refused'), aiofox_exceptions.ConnectionError, 'warning'),
                 (ValueError('bug'), aiofox_exceptions.DownloadError, 'error'))
        for exc, expected, level in cases:
            with self.subTest(error=type(exc).__name__):
                log = MagicMock()
                with self.assertRaises(expected) as caught:
                    raise_download_error(exc, Request('http://example.com/'), log)
                self.assertIs(caught.exception.__cause__, exc)
                self.assertEqual(getattr(log, level).call_count, 1)
                self.assertEqual(sum(call.call_count for call in (log.warning, log.error)), 1)


# -- the headers container ---------------------------------------------------


class TestHeadersContainer(unittest.IsolatedAsyncioTestCase):
    """The HTTP handlers and the downloader stats expect ``anti_header.Headers``;
    a Request built without headers keeps a plain dict there."""

    async def test_adding_a_header_gives_the_request_the_expected_container(self):
        request = Request('http://example.com/')
        self.assertIsInstance(request.headers, dict)
        await make_middleware(UserAgentMiddleware, USER_AGENT='a/1').process_request(request, SPIDER)
        self.assertEqual(request.headers.getlist('User-Agent'), [b'a/1'])
        # what is already there survives the conversion
        request = Request('http://example.com/', headers={'X-A': '1', b'X-B': b'2'})
        await make_middleware(DefaultHeadersMiddleware, DEFAULT_HEADERS={'X-C': '3'}).process_request(
            request, SPIDER)
        self.assertEqual(request.headers.getlist('X-A'), [b'1'])
        self.assertEqual(request.headers.getlist('X-B'), [b'2'])
        self.assertEqual(request.headers.getlist('X-C'), [b'3'])

    def test_the_request_representation_accepts_every_container(self):
        def representation(headers):
            return request_httprepr(Request('http://example.com/path', headers=headers))
        self.assertIn(b'GET /path HTTP/1.1', representation({}))
        for headers in ({'User-Agent': 'a/1'}, {b'User-Agent': b'a/1'}, AntiHeaders({'User-Agent': 'a/1'})):
            with self.subTest(container=type(headers).__name__):
                self.assertIn(b'User-Agent: a/1', representation(headers))


# -- what reaches the spider -------------------------------------------------


class _ParsingSpider(Spider):
    """Records what its callback and its errback receive."""

    name = 'parsing'

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.parsed = []
        self.failed = []

    async def parse(self, spider_response):
        self.parsed.append(spider_response)
        yield

    async def errback(self, failure):
        self.failed.append(failure)
        yield


class TestIgnoredRequests(unittest.IsolatedAsyncioTestCase):
    """An ``IgnoreRequest`` raised by a middleware is not a spider error."""

    def setUp(self):
        self.crawler = call_grace_instance(Crawler, _ParsingSpider, settings=Settings({'LOG_LEVEL': 'CRITICAL'}))
        self.crawler.engine = SimpleNamespace(request_finished=AsyncMock())
        self.spider = self.crawler.spider
        self.scraper = call_grace_instance('scraper', self.crawler)

    async def asyncTearDown(self):
        if self.scraper.slot is not None:
            await self.scraper.close_spider(self.spider)

    async def test_without_an_errback_the_response_is_dropped_silently(self):
        await self.scraper.open_spider(self.spider)
        request = Request('http://example.com/missing', callback=self.spider.parse)
        failure = HttpError(response(request.url, status=404))

        await self.scraper.enqueue_scrape(failure, request, self.spider, request)
        await asyncio.sleep(0.05)

        self.assertEqual(self.spider.parsed, [])
        self.assertNotIn('spider_exceptions/HttpError', self.crawler.stats.get_stats())
        self.crawler.engine.request_finished.assert_awaited_once_with(request)

    async def test_an_errback_receives_what_was_raised(self):
        await self.scraper.open_spider(self.spider)
        request = Request('http://example.com/missing', errback=self.spider.errback)
        failure = HttpError(response(request.url, status=404))

        await self.scraper.enqueue_scrape(failure, request, self.spider, request)
        await asyncio.sleep(0.05)

        self.assertEqual(self.spider.failed, [failure])
        self.crawler.engine.request_finished.assert_awaited_once_with(request)


class TestResponseJson(unittest.IsolatedAsyncioTestCase):

    async def test_a_response_without_a_library_behind_it_is_parsed_here(self):
        # what the browser handler and the HTTP cache build
        for body in (b'{"message": "late data"}', b'[1, 2, 3]'):
            parsed = await TextResponse('http://example.com/api', body=body).json
            self.assertEqual(parsed, json.loads(body))

    async def test_a_library_response_is_parsed_by_its_library(self):
        library = httpx.Response(200, json={'message': 'late data'})
        parsed = await TextResponse('http://example.com/api', body=library.content, _response=library).json
        self.assertEqual(parsed, {'message': 'late data'})


if __name__ == '__main__':
    unittest.main()

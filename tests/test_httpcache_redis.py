"""The HTTP cache kept in Redis: what is stored and read back, the keys, the
expiry, a Redis that cannot be reached, the synchronous client, and two
crawls of which the second is served by Redis. fakeredis stands in for the
server."""
import importlib.util
import json
import os
import tempfile
import time
import unittest
from unittest.mock import MagicMock, patch

from redis.exceptions import ConnectionError as RedisConnectionError

from aiofox import call_grace_instance
from aiofox.crawler import Crawler
from aiofox.http import Request
from aiofox.http.response.text import TextResponse
from aiofox.libs.httpcache import CacheStorage, FileSystemCacheStorage, HttpCacheMiddleware
from aiofox.libs.httpcache import redis_storage
from aiofox.libs.httpcache.redis_storage import RedisCacheStorage
from aiofox.queue.redis import create_sync_redis_client
from aiofox.settings import Settings
from aiofox.spider import Spider
from aiofox.utils.headers import plain_headers
from aiofox.utils.log import LogFormatter, logger

from test_crawl_e2e import _CrawlCase
from test_middlewares_e2e import _Recording

FAKE_REDIS = importlib.util.find_spec('fakeredis') is not None
if FAKE_REDIS:
    from fakeredis import FakeRedis, FakeServer


def setUpModule():
    LogFormatter.get_logger(logger, settings=Settings({'LOG_LEVEL': 'CRITICAL'}))


class _Spider(Spider):
    name = 'quotes'

    async def parse(self, response):
        yield


SPIDER = _Spider()
URL = 'http://example.com/page'
# newlines in the body: only the first one ends the JSON line
BODY = b'<html><body>line one\nline two\n\x00\xff caf\xc3\xa9</body></html>'
HEADERS = {'Content-Type': 'text/html; charset=utf-8', 'X-Name': 'caf\xe9'}
REDIS_STORAGE = 'aiofox.libs.httpcache.RedisCacheStorage'


def page(**kwargs):
    return TextResponse(URL, **{'headers': HEADERS, 'body': BODY, **kwargs})


def stored_headers(response):
    """The headers of *response* as ``{lowercase name: value}``, both as text."""
    return {name.decode('latin-1').lower(): value.decode('utf-8')
            for name, value in plain_headers(response.headers).items()}


class TestSyncRedisClient(unittest.TestCase):
    """What the storage, the database pipelines and the commands use outside the event loop."""

    def test_client_from_a_url(self):
        client = create_sync_redis_client('redis://:secret@redis.example.com:6380/2')
        kwargs = client.connection_pool.connection_kwargs
        self.assertEqual((kwargs['host'], kwargs['port'], kwargs['db']), ('redis.example.com', 6380, 2))
        self.assertEqual(kwargs['password'], 'secret')

    def test_client_from_a_dict(self):
        client = create_sync_redis_client({'host': '127.0.0.1', 'port': 6379, 'db': 1})
        kwargs = client.connection_pool.connection_kwargs
        self.assertEqual((kwargs['host'], kwargs['port'], kwargs['db']), ('127.0.0.1', 6379, 1))

    def test_defaults_give_way_to_the_connection(self):
        client = create_sync_redis_client({'host': 'redis.example.com', 'socket_timeout': 9},
                                          socket_timeout=5, socket_connect_timeout=5)
        kwargs = client.connection_pool.connection_kwargs
        self.assertEqual((kwargs['host'], kwargs['socket_timeout'], kwargs['socket_connect_timeout']),
                         ('redis.example.com', 9, 5))

    def test_without_a_connection_description(self):
        # the client's own defaults, as for the scheduler; nothing is sent before a command
        client = create_sync_redis_client(None)
        self.assertIsNotNone(client.connection_pool)


class TestRedisCacheStorage(unittest.TestCase):
    """A RedisCacheStorage on a Redis of its own for each storage."""

    def storage(self, **settings):
        settings = Settings({'LOG_LEVEL': 'CRITICAL', **settings})
        return RedisCacheStorage(settings, server=FakeRedis(server=FakeServer()))

    def setUp(self):
        if not FAKE_REDIS:
            self.skipTest('fakeredis is not installed')

    def test_what_is_stored_is_what_comes_back(self):
        storage = self.storage()
        response = page(status=206, flags=['playwright'])
        storage.store_response(SPIDER, 'abc', response)
        back = storage.retrieve_response(SPIDER, 'abc')
        self.assertEqual((back.status, back.url, back.body), (206, URL, BODY))
        self.assertEqual(stored_headers(back), stored_headers(response))
        self.assertEqual(stored_headers(back)['x-name'], 'caf\xe9')
        self.assertEqual(back.flags, ['playwright'])
        self.assertLessEqual(abs(back.cached_at - time.time()), 5)
        self.assertIsNone(storage.retrieve_response(SPIDER, 'other'))
        self.assertEqual(storage.errors, 0)

    def test_the_same_as_what_the_storage_on_disk_keeps(self):
        disk = FileSystemCacheStorage(Settings({'HTTPCACHE_DIR': os.path.join(tempfile.mkdtemp(), 'cache')}))
        redis = self.storage()
        response = page(flags=['redirected'])
        disk.store_response(SPIDER, 'abc', response)
        redis.store_response(SPIDER, 'abc', response)
        from_disk, from_redis = disk.retrieve_response(SPIDER, 'abc'), redis.retrieve_response(SPIDER, 'abc')
        for attribute in ('status', 'url', 'body', 'flags'):
            self.assertEqual(getattr(from_redis, attribute), getattr(from_disk, attribute), attribute)
        self.assertEqual(stored_headers(from_redis), stored_headers(from_disk))
        self.assertAlmostEqual(from_redis.cached_at, from_disk.cached_at, delta=1)

    def test_the_keys(self):
        storage = self.storage()
        storage.store_response(SPIDER, 'abc', page())
        self.assertEqual([key.decode() for key in storage.server.keys('*')], ['quotes:httpcache:abc'])
        custom = self.storage(HTTPCACHE_KEY='%(spider)s:pages')
        custom.store_response(SPIDER, 'abc', page())
        self.assertEqual([key.decode() for key in custom.server.keys('*')], ['quotes:pages:abc'])

    def test_the_value_is_a_json_line_and_the_body(self):
        storage = self.storage()
        storage.store_response(SPIDER, 'abc', page(status=404, flags=['playwright']))
        value = storage.server.get('quotes:httpcache:abc')
        header, separator, body = value.partition(b'\n')
        self.assertEqual((separator, body), (b'\n', BODY))
        entry = json.loads(header)
        self.assertEqual(sorted(entry), ['created', 'flags', 'headers', 'status', 'url'])
        self.assertEqual((entry['status'], entry['url'], entry['flags']), (404, URL, ['playwright']))
        # the header bytes as latin-1 text: "café" is what UTF-8 made of it
        self.assertEqual({name.lower(): value for name, value in entry['headers'].items()},
                         {'content-type': 'text/html; charset=utf-8', 'x-name': 'caf\xc3\xa9'})

    def test_an_entry_expires_after_the_expiration_time(self):
        storage = self.storage(HTTPCACHE_EXPIRATION_SECS=60)
        storage.store_response(SPIDER, 'abc', page())
        ttl = storage.server.ttl('quotes:httpcache:abc')
        self.assertTrue(0 < ttl <= 60, ttl)
        # 0 keeps it for ever
        storage = self.storage()
        storage.store_response(SPIDER, 'abc', page())
        self.assertEqual(storage.server.ttl('quotes:httpcache:abc'), -1)

    def test_a_value_this_storage_did_not_write_is_a_miss(self):
        storage = self.storage()
        for value in (b'not from here', b'{"status": 200}\nbody', b'[1, 2]\nbody', b'{"status": 200, "url": "http://example.com/", "headers": {}, "flags": [], "created": "lately"}\nbody'):
            with self.subTest(value=value):
                storage.server.set('quotes:httpcache:abc', value)
                self.assertIsNone(storage.retrieve_response(SPIDER, 'abc'))
        self.assertEqual(storage.errors, 0)

    def test_the_connection_waits_no_longer_than_five_seconds(self):
        settings = Settings({'REDIS_URI': 'redis://redis.example.com:6379/1'})
        with patch.object(redis_storage, 'create_sync_redis_client', return_value=MagicMock()) as create:
            RedisCacheStorage(settings)
        create.assert_called_once_with('redis://redis.example.com:6379/1',
                                       socket_connect_timeout=5.0, socket_timeout=5.0)

    def test_the_connections_are_given_up_on_close(self):
        storage = self.storage()
        storage.retrieve_response(SPIDER, 'abc')
        with patch.object(storage.server.connection_pool, 'disconnect',
                          wraps=storage.server.connection_pool.disconnect) as disconnect:
            storage.close()
        disconnect.assert_called_once()

    def test_a_storage_may_have_nothing_to_close(self):
        # the base class: nothing is held, and closing it is allowed
        CacheStorage(Settings()).close()


class _DownRedis:
    """A Redis that cannot be reached: every command fails."""

    def get(self, key):
        raise RedisConnectionError('Error 111 connecting to redis:6379. Connection refused.')

    def set(self, key, value, ex=None):
        raise RedisConnectionError('Error 111 connecting to redis:6379. Connection refused.')


class TestTheCacheMiddlewareOnRedis(unittest.IsolatedAsyncioTestCase):

    def setUp(self):
        if not FAKE_REDIS:
            self.skipTest('fakeredis is not installed')

    def middleware(self, client=None):
        """The cache middleware built from settings, on *client* (a fakeredis of its own by default)."""
        client = FakeRedis(server=FakeServer()) if client is None else client
        settings = Settings({'LOG_LEVEL': 'CRITICAL', 'HTTPCACHE_ENABLED': True,
                             'HTTPCACHE_STORAGE': REDIS_STORAGE})
        with patch.object(redis_storage, 'create_sync_redis_client', return_value=client):
            crawler = call_grace_instance(Crawler, _Spider, settings=settings)
            middleware = crawler.DI.create_instance(HttpCacheMiddleware, crawler.settings, crawler)
        self.assertIsInstance(middleware.storage, RedisCacheStorage)
        return middleware

    async def test_store_then_serve(self):
        middleware = self.middleware()
        request = Request('http://example.com/api')
        response = TextResponse(request.url, headers={'Content-Type': 'application/json'},
                                body=b'{"message": "late data"}')
        self.assertIs(await middleware.process_response(request, response, SPIDER), response)
        cached = await middleware.process_request(Request('http://example.com/api'), SPIDER)
        # no HTTP library stands behind a cached response: the body is parsed here
        self.assertEqual(await cached.json, {'message': 'late data'})
        self.assertEqual(cached.flags, ['cached', 'fresh'])
        for key, value in (('httpcache/store', 1), ('httpcache/retrieve', 1), ('httpcache/hit', 1)):
            self.assertEqual(middleware.stats.get_value(key), value, key)
        self.assertIsNone(middleware.stats.get_value('httpcache/error'))

    async def test_a_spider_that_closes_gives_up_the_connections(self):
        middleware = self.middleware()
        storage = middleware.storage
        with patch.object(storage.server.connection_pool, 'disconnect',
                          wraps=storage.server.connection_pool.disconnect) as disconnect:
            await middleware.spider_closed(SPIDER, 'finished')
        disconnect.assert_called_once()

    async def test_a_redis_that_cannot_be_reached_does_not_take_the_crawl_down(self):
        middleware = self.middleware(client=_DownRedis())
        request = Request('http://example.com/page')
        with patch.object(redis_storage._module_logger, 'log') as log:
            # nothing can be read: a miss
            self.assertIsNone(await middleware.process_request(request, SPIDER))
            response = page()
            # nothing can be stored: the response goes on all the same
            self.assertIs(await middleware.process_response(request, response, SPIDER), response)
            self.assertIsNone(await middleware.process_request(Request(URL), SPIDER))
        self.assertEqual(middleware.storage.errors, 3)
        stats = middleware.stats.get_stats()
        self.assertEqual((stats['httpcache/error'], stats['httpcache/miss']),
                         (3, 2))
        self.assertNotIn('httpcache/store', stats)
        # said once at WARNING: a Redis that is down fails every request
        self.assertEqual([call.args[0] for call in log.call_args_list], ['WARNING', 'DEBUG', 'DEBUG'])


@unittest.skipUnless(FAKE_REDIS, 'fakeredis is not installed')
class TestRedisHttpCacheEndToEnd(_CrawlCase):

    async def test_the_second_crawl_is_served_from_redis(self):
        server = FakeServer()
        settings = {'HTTPCACHE_ENABLED': True, 'HTTPCACHE_STORAGE': REDIS_STORAGE}
        with patch.object(redis_storage, 'create_sync_redis_client',
                          side_effect=lambda *args, **kwargs: FakeRedis(server=server)):
            await self.crawl(_Recording, [f'{self.base}/ok', f'{self.base}/flaky'], **settings)
            second, _ = await self.crawl(_Recording, [f'{self.base}/ok', f'{self.base}/flaky'],
                                         **settings)
        # /flaky answered 503 twice before its 200; nothing was downloaded a second time
        self.assertEqual((self.hits('/ok'), self.hits('/flaky')), (1, 3))
        self.assertEqual(second.stats.get_value('httpcache/hit'), 2)
        self.assertIsNone(second.stats.get_value('httpcache/error'))
        for response in second.spider.received:
            self.assertIn('cached', response.flags)
            self.assertIn('fresh', response.flags)
        self.assertEqual([response.status for response in second.spider.received], [200, 200])
        # the page, and the final answer of /flaky: the error answers were not kept
        self.assertEqual(len(FakeRedis(server=server).keys('mw_recording:httpcache:*')), 2)

    async def test_the_crawl_goes_on_while_redis_is_down(self):
        settings = {'HTTPCACHE_ENABLED': True, 'HTTPCACHE_STORAGE': REDIS_STORAGE}
        with patch.object(redis_storage, 'create_sync_redis_client', return_value=_DownRedis()):
            first, _ = await self.crawl(_Recording, [f'{self.base}/ok', f'{self.base}/b'], **settings)
            second, _ = await self.crawl(_Recording, [f'{self.base}/ok', f'{self.base}/b'], **settings)
        # every page was downloaded twice: nothing could be kept
        self.assertEqual((self.hits('/ok'), self.hits('/b')), (2, 2))
        for crawler in (first, second):
            self.assertEqual(len(crawler.spider.received), 2)
            self.assertEqual(crawler.stats.get_value('httpcache/error'), 4)
            self.assertIsNone(crawler.stats.get_value('httpcache/store'))


if __name__ == '__main__':
    unittest.main()

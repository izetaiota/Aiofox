"""HTTP cache for the downloader (settings ``HTTPCACHE_*``).

Off by default. When it is on, the responses are written the first time they
are downloaded (or rendered) and served from there the next times: while
writing a parser, a page is fetched once however many times the crawl is
started again.

The cache is one downloader middleware, :class:`HttpCacheMiddleware`, built
from two replaceable parts:

- a *storage*, keeping the responses: on disk (:class:`FileSystemCacheStorage`,
  the default) or in Redis (:class:`RedisCacheStorage`), or a class of your
  own after :class:`CacheStorage`;
- a *policy*, deciding what is cached and when a cached response is used
  (:class:`DummyPolicy`).
"""
from aiofox.libs.httpcache.middleware import HttpCacheMiddleware
from aiofox.libs.httpcache.policy import CachePolicy, DummyPolicy
from aiofox.libs.httpcache.redis_storage import RedisCacheStorage
from aiofox.libs.httpcache.storage import CacheStorage, FileSystemCacheStorage

__all__ = ['CachePolicy', 'CacheStorage', 'DummyPolicy', 'FileSystemCacheStorage',
           'HttpCacheMiddleware', 'RedisCacheStorage']

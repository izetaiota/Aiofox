"""The HTTP cache as a downloader middleware (setting ``HTTPCACHE_ENABLED``)."""
from __future__ import annotations

import asyncio
import hashlib
from typing import TYPE_CHECKING, Any, Self

from aiofox import signals
from aiofox.dupefilters import request_fingerprint
from aiofox.exceptions import NotConfigured
from aiofox.inject import load_object
from aiofox.utils.log import logger as _module_logger

if TYPE_CHECKING:
    from aiofox.crawler import Crawler
    from aiofox.http import Request, Response
    from aiofox.settings import Settings


class HttpCacheMiddleware:
    """Answer requests with the response stored for them, and store new responses.

    A request is matched with its stored response by *cache key*: the request
    fingerprint (method, URL, payload), in a namespace of its own for browser
    requests, so that a rendered page and its plain HTML never mix. A request
    may choose its key with ``meta["cache_key"]`` (a string, or a callable
    returning one), and keep itself out of the cache with
    ``meta["dont_cache"] = True``.

    A response served from the cache has the ``cached`` flag; what is stored
    is decided by the policy and where by the storage (see ``aiofox.libs.httpcache``).

    A storage that cannot do its work (``RedisCacheStorage`` with a Redis that
    is down) says so in its ``errors`` attribute: the crawl goes on, without
    the cache, and ``httpcache/error`` counts the failures.
    """

    def __init__(self, settings: Settings, stats: Any = None) -> None:
        if not settings.getbool('HTTPCACHE_ENABLED'):
            raise NotConfigured
        self.settings = settings
        self.storage = load_object(settings['HTTPCACHE_STORAGE'])(settings)
        self.policy = load_object(settings['HTTPCACHE_POLICY'])(settings)
        self.stats = stats
        self.logger = getattr(self, 'logger', None) or _module_logger
        self._io_lock = asyncio.Lock()

    @classmethod
    def from_crawler(cls, crawler: Crawler) -> Self:
        middleware = cls(crawler.settings, getattr(crawler, 'stats', None))
        crawler.signals.connect(middleware.spider_closed, signal=signals.spider_closed)
        return middleware

    async def process_request(self, request: Request, spider: Any) -> Response | None:
        if not self.policy.should_cache_request(request):
            return None
        key = self._cache_key(request)
        cached = await self._stored_of(spider, key)
        self._count('httpcache/retrieve')
        if cached is None:
            self._count('httpcache/miss')
            self.logger.debug("Cache miss for {request}", **{'request': request}, extra={'spider': spider})
            return None
        cached.flags.append('cached')
        if self.policy.should_use_cached_response(cached, request) \
                and self.policy.is_cached_response_fresh(cached, request):
            self._count('httpcache/hit')
            cached.flags.append('fresh')
            self.logger.debug("Cache hit for {request}", **{'request': request}, extra={'spider': spider})
            return cached
        # too old to be used as it is: the page is downloaded and stored again
        self._count('httpcache/stale')
        self.logger.debug("Cache is stale for {request}", **{'request': request}, extra={'spider': spider})
        return None

    async def process_response(self, request: Request, response: Response, spider: Any) -> Response:
        if 'cached' in response.flags:
            return response
        if not self.policy.should_cache_request(request) \
                or not self.policy.should_cache_response(response, request):
            self._count('httpcache/uncacheable')
            return response
        key = self._cache_key(request)
        async with self._io_lock:
            errors = getattr(self.storage, 'errors', 0)
            await asyncio.to_thread(self.storage.store_response, spider, key, response)
            failed = self._count_failures(errors)
        if not failed:
            self._count('httpcache/store')
        return response

    async def spider_closed(self, spider: Any, reason: str = 'finished') -> None:
        """Let go of what the storage holds: the crawl is over."""
        close = getattr(self.storage, 'close', None)
        if close is not None:
            await asyncio.to_thread(close)

    async def _stored_of(self, spider: Any, key: str) -> Response | None:
        """What the storage has for *key*; a storage that cannot be reached has nothing."""
        async with self._io_lock:
            errors = getattr(self.storage, 'errors', 0)
            cached = await asyncio.to_thread(self.storage.retrieve_response, spider, key)
            self._count_failures(errors)
        return cached

    def _count_failures(self, errors_before: int) -> int:
        failed = max(0, getattr(self.storage, 'errors', 0) - errors_before)
        if failed:
            self._count('httpcache/error', failed)
        return failed

    def _count(self, key: str, count: int = 1) -> None:
        if self.stats:
            self.stats.inc_value(key, count=count)

    @staticmethod
    def _cache_key(request: Request) -> str:
        key = request.meta.get('cache_key')
        if callable(key):
            key = key(request)
        if key is None:
            mode = 'browser' if request.meta.get('playwright', False) else 'http'
            key = f'{mode}:{request_fingerprint(request)}'
        return hashlib.sha1(str(key).encode('utf-8')).hexdigest()

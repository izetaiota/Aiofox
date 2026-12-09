"""The HTTP cache kept in Redis (setting ``HTTPCACHE_STORAGE``)."""
from __future__ import annotations

import json

from typing import TYPE_CHECKING, Any

from redis.exceptions import RedisError

from aiofox.libs.httpcache.storage import CacheStorage, cache_entry, response_from_entry
from aiofox.queue.redis import create_sync_redis_client
from aiofox.utils.log import logger as _module_logger

if TYPE_CHECKING:
    from aiofox.http import TextResponse
    from aiofox.http.response import Response
    from aiofox.settings import Settings
    from aiofox.spider import Spider

# the JSON line of a stored response ends here; what follows is the body as it was received
LINE_END = b'\n'
# seconds to wait for Redis, for the connection and for each command: the cache is a
# convenience, a crawl must not sit waiting for it
TIMEOUT = 5.0


class RedisCacheStorage(CacheStorage):
    """One Redis value per response: a line of JSON (status, URL, headers, flags,
    when it was stored) followed by the body as it was received.

    Nothing is pickled: on a cache that several machines share, nobody should
    unpickle what someone else wrote.

    Settings: ``REDIS_URI`` or ``REDIS_TCP`` (the connection, as for the
    scheduler), ``HTTPCACHE_KEY`` (the prefix of the keys, ``%(spider)s``
    being the spider's name) and ``HTTPCACHE_EXPIRATION_SECS`` (how long Redis
    keeps an entry; 0, for ever).

    A Redis that cannot be reached does not take the crawl down: a response
    that cannot be read counts as a miss, one that cannot be stored is left
    out. Both are counted in ``errors`` and logged, once at WARNING.
    """

    def __init__(self, settings: Settings, server: Any = None) -> None:
        super().__init__(settings)
        self.prefix = settings.get('HTTPCACHE_KEY') or '%(spider)s:httpcache'
        self.expiration = max(0, settings.getint('HTTPCACHE_EXPIRATION_SECS'))
        self.logger = _module_logger
        self.errors = 0
        if server is None:
            server = create_sync_redis_client(
                settings.get('REDIS_URI') or settings.get('REDIS_TCP'),
                socket_connect_timeout=TIMEOUT, socket_timeout=TIMEOUT)
        self.server = server

    def key(self, spider: Spider, key: str) -> str:
        """The Redis key of the response cached for *key* by *spider*."""
        return f'{self.prefix % {"spider": spider.name}}:{key}'

    def retrieve_response(self, spider: Spider, key: str) -> TextResponse | None:
        redis_key = self.key(spider, key)
        try:
            stored = self.server.get(redis_key)
        except RedisError as exc:
            self._failed(f'could not read {redis_key}', exc)
            return None
        if not isinstance(stored, bytes):
            # nothing there, or not what this storage wrote
            return None
        header, _, body = stored.partition(LINE_END)
        try:
            entry = json.loads(header)
            # header names and values went through JSON as text: latin-1 gives every byte back
            entry['headers'] = {name.encode('latin-1'): value.encode('latin-1')
                                for name, value in entry['headers'].items()}
        except (ValueError, TypeError, KeyError, AttributeError):
            return None
        entry['body'] = body
        return response_from_entry(entry)

    def store_response(self, spider: Spider, key: str, response: Response) -> None:
        entry = cache_entry(response)
        # everything of the entry but the body goes into the JSON line
        header = {name: value for name, value in entry.items() if name not in ('body', 'headers')}
        # header names and values are bytes: as latin-1 text they survive JSON unchanged
        header['headers'] = {name.decode('latin-1'): value.decode('latin-1')
                             for name, value in entry['headers'].items()}
        value = json.dumps(header).encode('utf-8') + LINE_END + entry['body']
        redis_key = self.key(spider, key)
        try:
            self.server.set(redis_key, value, ex=self.expiration or None)
        except RedisError as exc:
            self._failed(f'could not store {redis_key}', exc)

    def close(self) -> None:
        """Give up the connections to Redis: the crawl is over."""
        pool = getattr(self.server, 'connection_pool', None)
        if pool is not None:
            try:
                pool.disconnect()
            except RedisError:
                pass

    def _failed(self, what: str, exc: Exception) -> None:
        self.errors += 1
        # once at WARNING: a Redis that is down fails every request, and one line says it
        self.logger.log('WARNING' if self.errors == 1 else 'DEBUG',
                        'HTTP cache: {what} ({exc})', **{'what': what, 'exc': exc})

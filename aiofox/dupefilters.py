"""Duplicate request filters.

A dupefilter decides whether a request was already scheduled. The scheduler
calls :meth:`BaseDupeFilter.request_seen` for every request whose
``dont_filter`` attribute is false, and drops the request when it returns
``True``. ``request_seen`` may be a coroutine (:class:`RedisDupeFilter`): the
scheduler awaits it when it is.
"""
from __future__ import annotations

import hashlib
import time

from collections.abc import Iterable
from typing import TYPE_CHECKING, Any

from w3lib.url import canonicalize_url

from aiofox.utils.log import logger
from aiofox.utils.tools import dumps_compact, to_bytes

if TYPE_CHECKING:
    from typing import Self

    from aiofox.crawler import Crawler
    from aiofox.http import Request
    from aiofox.spider import Spider


def _payload_bytes(request: Request) -> bytes:
    """Serialize the request payload so that equal payloads give equal bytes.

    A payload kept as an object (the ``json`` of a request, the form data of a
    ``FormRequest``) is written as compact JSON, in one fixed way whatever the
    defaults of ``json``: the text is what the fingerprint is made of.
    """
    json_payload = getattr(request, 'json', None)
    if json_payload is not None:
        return to_bytes(dumps_compact(json_payload, sort_keys=True, default=str))
    body = getattr(request, 'body', None)
    if body is None:
        return b''
    if isinstance(body, bytes):
        return body
    if isinstance(body, str):
        return to_bytes(body)
    # FormRequest keeps its form data as a dict
    return to_bytes(dumps_compact(body, sort_keys=True, default=str))


def request_fingerprint(request: Request) -> str:
    """Return a stable fingerprint for *request*.

    The fingerprint covers the HTTP method, the canonicalized URL (query
    parameters sorted, fragment removed) and the payload (``json`` or
    ``body``). Headers and cookies are deliberately excluded, so two requests
    are duplicates only when they would produce the same HTTP request.
    """
    fp = hashlib.sha1()
    fp.update(to_bytes(request.method))
    fp.update(b'\x00')
    fp.update(to_bytes(canonicalize_url(request.url)))
    fp.update(b'\x00')
    fp.update(_payload_bytes(request))
    return fp.hexdigest()


class BaseDupeFilter:

    @classmethod
    def from_crawler(cls, crawler: Crawler) -> Self:
        return cls()

    def request_seen(self, request: Request) -> Any:
        """Return ``True`` if *request* was seen before.

        A filter may answer with a coroutine instead: the scheduler awaits
        whatever comes back (``RedisDupeFilter`` does).
        """
        raise NotImplementedError(
            '{} request_seen method must define'.format(self.__class__.__name__))

    def open(self) -> Any:
        pass

    def close(self, reason: str) -> Any:
        pass

    def log(self, request: Request, spider: Spider) -> None:
        """Log that *request* was filtered out as a duplicate."""


class _DuplicateLogger:
    """``log`` shared by the built-in dupefilters.

    Duplicates are logged at DEBUG level: all of them when ``debug`` is on,
    otherwise only the first ``logcount`` of them.
    """

    debug = False
    logcount = 60
    logged = 0

    def log(self, request: Request, spider: Spider) -> None:
        if self.debug:
            logger.debug("Filtered duplicate request: {request}",
                         **{'request': request}, extra={'spider': spider})
            return
        if self.logged < self.logcount:
            self.logged += 1
            if self.logged == self.logcount:
                logger.debug("Filtered duplicate request: {request}"
                             " - no more duplicates will be shown (see DUPEFILTER_DEBUG)",
                             **{'request': request}, extra={'spider': spider})
            else:
                logger.debug("Filtered duplicate request: {request}",
                             **{'request': request}, extra={'spider': spider})


class MemoryDupeFilter(BaseDupeFilter, _DuplicateLogger):
    """Dupefilter that keeps request fingerprints in an in-process set."""

    def __init__(self, debug: bool = False, logcount: int = 60) -> None:
        self.fingerprints: set[str] = set()
        self.debug = debug
        self.logcount = logcount
        self.logged = 0

    @classmethod
    def from_crawler(cls, crawler: Crawler) -> Self:
        return cls(
            debug=crawler.settings.getbool('DUPEFILTER_DEBUG'),
            logcount=crawler.settings.getint('DUPEFILTER_LOGCOUNT'),
        )

    def request_seen(self, request: Request) -> bool:
        fp = request_fingerprint(request)
        if fp in self.fingerprints:
            return True
        self.fingerprints.add(fp)
        return False

    def load_fingerprints(self, fingerprints: Iterable[str]) -> None:
        """Remember *fingerprints* as already seen (used to resume a saved crawl)."""
        self.fingerprints.update(fingerprints)

    def open(self) -> None:
        pass

    def close(self, reason: str) -> None:
        self.fingerprints.clear()


_REQUEST_SEEN_WITH_TIMEOUT_SCRIPT = """
local added = redis.call('ZADD', KEYS[1], 'NX', ARGV[2], ARGV[1])
if added == 1 then
    return 1
end
local first = redis.call('ZSCORE', KEYS[1], ARGV[1])
if not first or (tonumber(ARGV[2]) - tonumber(first)) > tonumber(ARGV[3]) then
    redis.call('ZADD', KEYS[1], ARGV[2], ARGV[1])
    return 1
end
return 0
"""


class RedisDupeFilter(BaseDupeFilter, _DuplicateLogger):
    """Dupefilter that keeps the request fingerprints in a Redis sorted set.

    Every worker configured with the same ``DUPEFILTER_KEY`` shares the set,
    so a request scheduled by one worker is filtered out by the others too.
    With ``DUPEFILTER_TIMEOUT`` set, a fingerprint is forgotten that many
    seconds after it was first seen.

    ``request_seen``, ``open`` and ``close`` are coroutines.
    """

    # expired fingerprints are removed every that many new fingerprints
    EXPIRE_EVERY = 1000

    def __init__(self, server: Any, key: str, debug: bool = False, logcount: int = 60, timeout: float | None = None) -> None:
        self.server = server
        self.key = key
        self.debug = debug
        self.logcount = logcount
        self.timeout = timeout
        self.logged = 0
        self._added = 0
        self._seen_script = server.register_script(_REQUEST_SEEN_WITH_TIMEOUT_SCRIPT) if timeout else None

    @classmethod
    def from_crawler(cls, crawler: Crawler) -> Self:
        from aiofox.queue.redis import create_redis_client

        settings = crawler.settings
        redis_tcp = settings.get('REDIS_URI') or settings.get('REDIS_TCP')
        key = settings.get('DUPEFILTER_KEY') % {'spider': crawler.spider.name}
        timeout = settings.get('DUPEFILTER_TIMEOUT')
        return cls(
            create_redis_client(redis_tcp),
            key,
            debug=settings.getbool('DUPEFILTER_DEBUG'),
            logcount=settings.getint('DUPEFILTER_LOGCOUNT'),
            timeout=float(timeout) if timeout else None,
        )

    async def request_seen(self, request: Request) -> bool:
        now = time.time()
        fp = request_fingerprint(request)
        if not self.timeout:
            added = await self.server.zadd(self.key, {fp: now}, nx=True)
            return not bool(added)
        if self._seen_script is None:
            self._seen_script = self.server.register_script(_REQUEST_SEEN_WITH_TIMEOUT_SCRIPT)
        added = await self._seen_script(keys=[self.key], args=[fp, now, self.timeout])
        if added:
            self._added += 1
            if self._added % self.EXPIRE_EVERY == 0:
                await self.expire()
            return False
        return True

    async def expire(self) -> int:
        """Forget the fingerprints seen more than ``timeout`` seconds ago."""
        if not self.timeout:
            return 0
        removed = await self.server.zremrangebyscore(self.key, '-inf', time.time() - self.timeout)
        return int(removed or 0)

    async def open(self) -> None:
        await self.expire()

    async def close(self, reason: str) -> None:
        await self.server.aclose()

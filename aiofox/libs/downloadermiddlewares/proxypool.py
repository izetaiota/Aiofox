"""A pool of proxies for the requests of a crawl (setting ``PROXY_POOL_ENABLED``).

The middleware hands each request a proxy of the pool and keeps score of how
the proxies do. It sits outside the HTTP cache and the retry, and inside the
automatic routing: a page served from the cache does not take a proxy, and a
connection that fails through a proxy is tried again with another one right
away, before the built-in retry and its backoff.
"""
from __future__ import annotations

import asyncio
import importlib.util
import time
from contextlib import suppress

from weakref import WeakKeyDictionary
from typing import TYPE_CHECKING, Any

import httpx

from aiofox import signals
from aiofox.exceptions import ConnectionError as DownloadConnectionError
from aiofox.exceptions import IgnoreRequest, NotConfigured
from aiofox.exceptions import TimeoutError as DownloadTimeoutError
from aiofox.libs.proxypool import Proxy, ProxyPool, parse_proxy_list
from aiofox.utils.log import logger as _module_logger

if TYPE_CHECKING:
    from aiofox.crawler import Crawler
    from aiofox.http import Request, Response

ON_EXHAUSTED = ('fail', 'direct')


class ProxyExhausted(IgnoreRequest):
    """No proxy of the pool can be used for the request (``PROXY_ON_EXHAUSTED = 'fail'``)."""


class ProxyPoolMiddleware:
    """Gives each request a proxy, and changes it when the proxy fails.

    Every request gets a proxy of the pool in ``meta["proxy"]``, with
    ``meta["proxy_pool"]`` to tell it from a proxy the spider chose. A proxy
    that fails with a timeout or a connection error, ``PROXY_RETRY_TIMES``
    times at the most for one request, is swapped for another one at once;
    the URLs that failed stay in ``meta["proxy_failed"]`` so they are not
    picked again for that request. Past that, the built-in retry takes over.
    After ``PROXY_MAX_FAILURES`` failures in a row a proxy is left out for
    ``PROXY_BAN_TIME`` seconds.

    ``meta["dont_use_proxy"] = True`` keeps a request away from the pool,
    and a request that already has a ``meta["proxy"]`` of its own keeps it.
    When no proxy can be used, ``PROXY_ON_EXHAUSTED`` decides: ``fail``
    drops the request (``ProxyExhausted``, which goes to its errback) so
    that it does not go out from the crawler's own address, ``direct`` lets
    it go without a proxy.

    ``PROXY_LIST_URL`` is read again every ``PROXY_REFRESH_INTERVAL``
    seconds. With ``PROXY_HEALTHCHECK_URL`` every proxy is tried through
    that URL from time to time: one that keeps failing is put out of the
    pool for good. The pool is on the crawler as ``crawler.proxy_pool``.
    """

    # what a proxy is blamed for: the connection to it, or through it, failing
    RETRY_ERRORS = (DownloadTimeoutError, DownloadConnectionError)
    # the status only a proxy answers with: 407, asking for its own credentials
    PROXY_STATUSES = (407,)

    def __init__(self, pool: ProxyPool, retry_times: int = 2, on_exhausted: str = 'fail', stats: Any = None,
                 list_url: str | None = None, refresh_interval: float = 300.0,
                 healthcheck_url: str | None = None, healthcheck_interval: float = 30.0,
                 healthcheck_fails: int = 10, healthcheck_timeout: float = 10.0, verify: bool = True) -> None:
        if on_exhausted not in ON_EXHAUSTED:
            raise ValueError(f'Unknown PROXY_ON_EXHAUSTED {on_exhausted!r}: {" or ".join(ON_EXHAUSTED)}')
        self.pool = pool
        self.retry_times = max(0, int(retry_times))
        self.on_exhausted = on_exhausted
        self.stats = stats
        self.list_url = list_url
        self.refresh_interval = refresh_interval
        self.healthcheck_url = healthcheck_url
        self.healthcheck_interval = healthcheck_interval
        self.healthcheck_fails = max(1, int(healthcheck_fails))
        self.healthcheck_timeout = healthcheck_timeout
        self.verify = verify
        self.logger = getattr(self, 'logger', None) or _module_logger
        self.crawler: Any = None
        # when a request went through its proxy, by request: gone when the request is
        self._started: WeakKeyDictionary[Any, float] = WeakKeyDictionary()
        self._client: httpx.AsyncClient | None = None
        self._tasks: list[asyncio.Task[None]] = []

    @classmethod
    def from_crawler(cls, crawler: Crawler) -> ProxyPoolMiddleware:
        if not crawler.settings.getbool('PROXY_POOL_ENABLED'):
            raise NotConfigured
        settings = crawler.settings
        pool = ProxyPool.from_settings(settings)
        o = cls(
            pool=pool,
            retry_times=settings.getint('PROXY_RETRY_TIMES'),
            on_exhausted=settings.get('PROXY_ON_EXHAUSTED'),
            stats=getattr(crawler, 'stats', None),
            list_url=settings.get('PROXY_LIST_URL'),
            refresh_interval=settings.getfloat('PROXY_REFRESH_INTERVAL'),
            healthcheck_url=settings.get('PROXY_HEALTHCHECK_URL'),
            healthcheck_interval=settings.getfloat('PROXY_HEALTHCHECK_INTERVAL'),
            healthcheck_fails=settings.getint('PROXY_HEALTHCHECK_FAILS'),
            verify=settings.getbool('DOWNLOAD_TLS_VERIFY'),
        )
        o.crawler = crawler
        # where the ban detection finds it (BAN_ACTION = 'proxy')
        crawler.proxy_pool = pool
        crawler.signals.connect(o.spider_opened, signal=signals.spider_opened)
        crawler.signals.connect(o.spider_closed, signal=signals.spider_closed)
        if not len(pool) and not o.list_url:
            o.logger.warning("The proxy pool is empty: set PROXY_LIST, PROXY_LIST_FILE or PROXY_LIST_URL")
        return o

    def _count(self, key: str, count: int = 1, spider: Any = None) -> None:
        if self.stats:
            self.stats.inc_value(key, count, spider=spider)

    def process_request(self, request: Request, spider: Any) -> None:
        if request.meta.get('dont_use_proxy'):
            return None
        # the proxy of the request is one the pool gave it (on an earlier attempt), or none
        if request.meta.get('proxy') and not request.meta.get('proxy_pool'):
            return None
        failed = request.meta.get('proxy_failed') or []
        proxy = self.pool.take(exclude=failed)
        if proxy is None:
            self._count('proxy/exhausted', spider=spider)
            if self.on_exhausted == 'direct':
                # a retry of a request that went through a proxy goes out without one
                request.meta.pop('proxy', None)
                request.meta.pop('proxy_pool', None)
                return None
            raise ProxyExhausted(f'No proxy of the pool can be used for {request}')
        request.meta['proxy'] = proxy.url
        request.meta['proxy_pool'] = True
        self._started[request] = time.monotonic()
        self._count('proxy/assigned', spider=spider)

    def process_response(self, request: Request, response: Response, spider: Any) -> Response | Request:
        if not request.meta.get('proxy_pool'):
            return response
        proxy = self.pool.get(request.meta.get('proxy'))
        if proxy is None:
            return response
        if response.status in self.PROXY_STATUSES:
            self._failed(proxy, spider)
            return self._swap_proxy(request, proxy, spider) or response
        else:
            self.pool.report_success(proxy, self._elapsed(request))
            self._count(f'proxy/success/{proxy.label}', spider=spider)
        return response

    def process_exception(self, request: Request, exception: BaseException, spider: Any) -> Request | None:
        if not request.meta.get('proxy_pool') or not isinstance(exception, self.RETRY_ERRORS):
            return None
        proxy = self.pool.get(request.meta.get('proxy'))
        if proxy is not None:
            self._failed(proxy, spider)
        return self._swap_proxy(request, proxy, spider)

    def _swap_proxy(self, request: Request, proxy: Proxy | None, spider: Any) -> Request | None:
        failed = request.meta.setdefault('proxy_failed', [])
        if proxy is not None and proxy.url not in failed:
            failed.append(proxy.url)
        if len(failed) > self.retry_times:
            # enough proxies tried: the built-in retry takes over, with its backoff
            return None
        self._count('proxy/retried', spider=spider)
        # the original request is already in the dupefilter, and so are the earlier retries
        retry = request.copy()
        retry.dont_filter = True
        return retry

    def _failed(self, proxy: Proxy, spider: Any) -> None:
        self.pool.report_failure(proxy)
        self._count(f'proxy/failure/{proxy.label}', spider=spider)

    def _elapsed(self, request: Request) -> float | None:
        started = self._started.pop(request, None)
        return time.monotonic() - started if started is not None else None

    # -- the proxy list and the health of the proxies -------------------------

    async def spider_opened(self, spider: Any) -> None:
        if self.list_url:
            # read now when there is nothing to start from, or when there is no later read
            if not len(self.pool) or self.refresh_interval <= 0:
                await self.refresh()
            if self.refresh_interval > 0:
                self._tasks.append(asyncio.create_task(self._keep_refreshing()))
        if self.healthcheck_url and self.healthcheck_interval > 0:
            self._tasks.append(asyncio.create_task(self._keep_checking()))

    async def spider_closed(self, spider: Any, reason: str) -> None:
        tasks, self._tasks = self._tasks, []
        for task in tasks:
            task.cancel()
        if tasks:
            with suppress(asyncio.CancelledError):
                await asyncio.gather(*tasks, return_exceptions=True)
        client, self._client = self._client, None
        if client is not None:
            await client.aclose()

    async def refresh(self) -> tuple[int, int] | None:
        """Read ``PROXY_LIST_URL`` again and make the pool hold what it lists: (added, removed),
        or ``None`` when it could not be read."""
        try:
            urls = parse_proxy_list(await self._fetch(self.list_url or ''))
        except Exception as exc:
            self.logger.warning("The proxy list {url} could not be read: {error}",
                                url=self.list_url, error=exc)
            return None
        added, removed = self.pool.replace_all(urls)
        self._count('proxy/refresh/added', len(added))
        self._count('proxy/refresh/removed', len(removed))
        self.logger.info("The proxy list now has {total} proxies: {added} added, {removed} removed",
                         total=len(self.pool), added=len(added), removed=len(removed))
        return len(added), len(removed)

    async def check_all(self) -> None:
        """Try every proxy of the pool that is not dead through the health check URL."""
        proxies = [proxy for proxy in self.pool if not proxy.dead]
        sem = asyncio.Semaphore(32)

        async def _guarded(proxy: Proxy) -> bool:
            async with sem:
                return await self._check(proxy)

        answers = await asyncio.gather(*(_guarded(proxy) for proxy in proxies))
        for proxy, ok in zip(proxies, answers):
            if ok:
                proxy.check_failures = 0
            else:
                proxy.check_failures += 1
                if proxy.check_failures >= self.healthcheck_fails:
                    proxy.dead = True
                    self._count('proxy/evicted')

    async def _check(self, proxy: Proxy) -> bool:
        """Whether the health check URL answers through *proxy*."""
        if proxy.scheme.startswith('socks') and importlib.util.find_spec('socksio') is None:
            # nothing here can go through a SOCKS proxy: leave it to the requests
            return True
        try:
            async with httpx.AsyncClient(proxy=proxy.url, timeout=self.healthcheck_timeout,
                                         verify=self.verify) as client:
                response = await client.get(self.healthcheck_url or '')
            return response.status_code < 400
        except Exception:
            return False

    async def _fetch(self, url: str) -> str:
        client = self._client
        if client is None:
            client = self._client = httpx.AsyncClient(timeout=self.healthcheck_timeout, verify=self.verify)
        response = await client.get(url)
        response.raise_for_status()
        return response.text

    async def _keep_refreshing(self) -> None:
        while True:
            await asyncio.sleep(self.refresh_interval)
            await self.refresh()

    async def _keep_checking(self) -> None:
        while True:
            await asyncio.sleep(self.healthcheck_interval)
            await self.check_all()

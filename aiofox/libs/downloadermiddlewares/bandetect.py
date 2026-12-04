"""Marking the responses that show the site refused them (setting ``BAN_DETECTION_ENABLED``).

Such a response is marked, so that a spider can tell it from the page it
asked for, and its request may be fetched again another way: a little later,
through another proxy, or in the browser. The middleware sits outside the
automatic routing: whether the site refused comes first, where the page is
fetched from next comes after.
"""
from __future__ import annotations

import asyncio
import inspect
import re

from typing import TYPE_CHECKING, Any, Self

from aiofox.exceptions import NotConfigured
from aiofox.http import Request
from aiofox.libs.downloadermiddlewares.retry import RetryMiddleware
from aiofox.utils.headers import get_header
from aiofox.utils.log import logger as _module_logger

if TYPE_CHECKING:
    from aiofox.crawler import Crawler
    from aiofox.http import Response

# kept as a module attribute so tests can replace the wait
_sleep = asyncio.sleep

ACTIONS = ('none', 'retry', 'proxy', 'browser')


class BanDetectionMiddleware:
    """Marks the responses the site refused, and fetches their requests again another way.

    A response is banned when the spider's ``is_banned(response)`` hook says
    so or, the hook having no opinion, when its status code is in
    ``BAN_STATUS_CODES``, one of the ``BAN_PATTERNS`` (case-insensitive
    regular expressions) is found in its text, or one of the ``BAN_SELECTORS``
    (CSS selectors) is found in its HTML. The hook may also say "not banned",
    which wins over the rules; it may be a coroutine function.

    A banned response has ``ban_reason`` (``spider``, ``status_403``,
    ``pattern`` or ``selector``) and the flags ``banned`` and
    ``banned_<reason>``. What happens to its request is ``BAN_ACTION``:
    ``none`` leaves the response as it is, ``retry`` fetches the request again
    after ``BAN_RETRY_DELAY`` seconds, ``proxy`` leaves the proxy the request
    went through out of the pool for ``PROXY_BAN_TIME`` seconds and fetches it
    again through another one, ``browser`` fetches it in the browser. The
    spider's ``handle_ban(response, reason)`` hook may return the request, or
    requests, to send instead; ``None`` there leaves it to ``BAN_ACTION``.

    A request is fetched again another way at the most ``BAN_MAX_DIVERT``
    times; then its response goes to the spider, marked. The requests sent
    that way carry ``meta["ban_reason"]`` and ``meta["ban_diverted"]``, and
    skip the duplicate filter. ``meta["dont_detect_ban"] = True`` keeps a
    request out of this. A response served from the HTTP cache is marked but
    never fetched again.
    """

    def __init__(self, status_codes: Any = (), patterns: Any = (), selectors: Any = (),
                 action: str = 'none', retry_delay: float = 5.0, max_after: float = 60.0,
                 max_divert: int = 1, ban_time: float = 300.0, stats: Any = None) -> None:
        if action not in ACTIONS:
            raise ValueError(f'Unknown BAN_ACTION {action!r}: {" or ".join(ACTIONS)}')
        self.status_codes = {int(code) for code in status_codes}
        self.patterns = [re.compile(pattern, re.IGNORECASE) for pattern in patterns]
        self.selectors = list(selectors)
        self.action = action
        self.retry_delay = max(0.0, float(retry_delay))
        self.max_after = float(max_after)
        self.max_divert = max(0, int(max_divert))
        self.ban_time = float(ban_time)
        self.stats = stats
        self.logger = getattr(self, 'logger', None) or _module_logger
        # where the proxy pool is (BAN_ACTION = 'proxy'); set by from_crawler
        self.crawler: Any = None
        self._warned_without_pool = False

    @classmethod
    def from_crawler(cls, crawler: Crawler) -> Self:
        settings = crawler.settings
        if not settings.getbool('BAN_DETECTION_ENABLED'):
            raise NotConfigured
        o = cls(
            status_codes=settings.getlist('BAN_STATUS_CODES'),
            patterns=settings.getlist('BAN_PATTERNS'),
            selectors=settings.getlist('BAN_SELECTORS'),
            action=settings.get('BAN_ACTION'),
            retry_delay=settings.getfloat('BAN_RETRY_DELAY'),
            max_after=settings.getfloat('RETRY_MAX_AFTER'),
            max_divert=settings.getint('BAN_MAX_DIVERT'),
            ban_time=settings.getfloat('PROXY_BAN_TIME'),
            stats=getattr(crawler, 'stats', None),
        )
        o.crawler = crawler
        return o

    def _count(self, key: str, spider: Any) -> None:
        if self.stats:
            self.stats.inc_value(key, spider=spider)

    async def process_response(self, request: Request, response: Response, spider: Any) -> Response | Request:
        if request.meta.get('dont_detect_ban'):
            return response
        reason = await self._why_banned(response, spider)
        response.ban_reason = reason
        if reason is None:
            return response
        response.flags.append('banned')
        response.flags.append(f'banned_{reason}')
        self._count('ban/detected', spider)
        self._count(f'ban/reason/{reason}', spider)
        diverted = int(request.meta.get('ban_diverted') or 0)
        if 'cached' in response.flags:
            return response
        if diverted >= self.max_divert:
            # fetched again another way as many times as allowed: the spider decides what to do
            self._count('ban/max_divert', spider)
            self.logger.warning(
                "Response {response} is still refused after {done} diversion(s) ({reason}): "
                "it goes to the spider as it is",
                **{'response': response, 'done': diverted, 'reason': reason}, extra={'spider': spider})
            return response
        action, requests = await self._diversion(request, response, reason, spider)
        if not requests:
            return response
        self._count(f'ban/diverted/{action}', spider)
        for again in requests[1:]:
            # a middleware hands back one request; the others go to the engine as a spider's would
            await self.crawler.engine.crawl(self._back(again, reason, diverted), spider)
        return self._back(requests[0], reason, diverted)

    async def _why_banned(self, response: Response, spider: Any) -> str | None:
        """Why *response* counts as banned, or ``None`` when it does not."""
        hook = getattr(spider, 'is_banned', None)
        if callable(hook):
            verdict = hook(response)
            if inspect.isawaitable(verdict):
                verdict = await verdict
            if verdict:
                return 'spider'
            if verdict is not None:
                # the spider knows this page and says it is a real one
                return None
        if response.status in self.status_codes:
            return f'status_{response.status}'
        if self.patterns:
            try:
                text = response.text
            except Exception:
                # not text, or not decodable: nothing to search
                text = ''
            if any(pattern.search(text) for pattern in self.patterns):
                return 'pattern'
        if self.selectors and self._has_markup(response):
            return 'selector'
        return None

    def _has_markup(self, response: Response) -> bool:
        """Whether one of the ``BAN_SELECTORS`` is in the HTML of *response*.

        Only HTML is examined: for anything else (an API's JSON, a file), and
        for a body that cannot be parsed, the answer is "no".
        """
        content_type = get_header(response.headers, 'Content-Type', '').lower()
        if content_type and 'html' not in content_type:
            return False
        css = getattr(response, 'css', None)
        if not callable(css):
            return False
        try:
            return any(css(selector) for selector in self.selectors)
        except Exception:
            return False

    async def _diversion(self, request: Request, response: Response, reason: str,
                         spider: Any) -> tuple[str, list[Request]]:
        """What is done about a banned *response*: the name of the way out and the requests it sends,
        ``(action, [])`` when the response is left alone."""
        hook = getattr(spider, 'handle_ban', None)
        if callable(hook):
            verdict = hook(response, reason)
            if inspect.isawaitable(verdict):
                verdict = await verdict
            if verdict is not None:
                return 'spider', self._requests_of(verdict)
        if self.action == 'retry':
            delay = self._delay(response)
            if delay > 0:
                self.logger.debug("Fetching {request} again in {delay:.2f} seconds: the site refused it ({reason})",
                                  **{'request': request, 'delay': delay, 'reason': reason}, extra={'spider': spider})
                await _sleep(delay)
            return self.action, [request]
        if self.action == 'proxy':
            return self.action, self._through_another_proxy(request, spider)
        if self.action == 'browser':
            if request.meta.get('playwright'):
                # it came from the browser already: fetching it there again would change nothing
                return self.action, []
            meta = dict(request.meta)
            # the browser takes its proxy from meta["playwright_proxy"]: the same one, so that the
            # request does not leave from another address. A request with a proxy of its own is
            # left alone by the proxy pool
            if meta.get('proxy'):
                meta['playwright_proxy'] = meta['proxy']
            meta.pop('proxy_pool', None)
            meta['playwright'] = True
            return self.action, [request.replace(meta=meta)]
        return self.action, []

    def _through_another_proxy(self, request: Request, spider: Any) -> list[Request]:
        """*request* to send through another proxy of the pool, or ``[]`` when there is none to change."""
        pool = getattr(self.crawler, 'proxy_pool', None)
        proxy = pool.get(request.meta.get('proxy')) if pool is not None and request.meta.get('proxy_pool') else None
        if proxy is None:
            if not self._warned_without_pool:
                self._warned_without_pool = True
                self.logger.warning(
                    "BAN_ACTION is 'proxy' but <{method} {url}> did not go through the proxy pool: "
                    "its response is marked and left alone (PROXY_POOL_ENABLED turns the pool on)",
                    **{'method': request.method, 'url': request.url}, extra={'spider': spider})
            return []
        # the site refused this proxy's address: leave it out for a while, and do not pick it again here
        proxy.disable(self.ban_time)
        failed = list(request.meta.get('proxy_failed') or [])
        if proxy.url not in failed:
            failed.append(proxy.url)
        return [request.replace(meta={**request.meta, 'proxy_failed': failed})]

    def _delay(self, response: Response) -> float:
        """Seconds to wait before fetching the request again: ``BAN_RETRY_DELAY``, or the
        ``Retry-After`` of a 429 / 503 when it is longer, never more than ``RETRY_MAX_AFTER``."""
        delay = self.retry_delay
        if response.status in (429, 503):
            retry_after = RetryMiddleware._get_retry_after(response)
            if retry_after is not None:
                delay = min(max(delay, retry_after), self.max_after)
        return delay

    @staticmethod
    def _back(request: Request, reason: str, diverted: int) -> Request:
        """*request* on its way back to the site: it knows why it was refused and how often it came back.

        It skips the duplicate filter: the request it comes from was seen already.
        """
        return request.replace(dont_filter=True, meta={
            **request.meta, 'ban_reason': reason, 'ban_diverted': diverted + 1})

    @staticmethod
    def _requests_of(verdict: Any) -> list[Request]:
        """The requests a ``handle_ban`` hook came back with: one request, or an iterable of them."""
        if isinstance(verdict, Request):
            return [verdict]
        try:
            requests = list(verdict)
        except TypeError:
            requests = None
        if requests is None or not all(isinstance(request, Request) for request in requests):
            raise TypeError('handle_ban(response, reason) must return a Request, an iterable of them or None, '
                            f'not {type(verdict).__name__}')
        return requests

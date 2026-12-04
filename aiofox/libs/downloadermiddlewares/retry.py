from __future__ import annotations

from datetime import datetime, timezone
from email.utils import parsedate_to_datetime

import asyncio
from typing import TYPE_CHECKING, Any, Self

from aiofox import exceptions as aiofox_exceptions
from aiofox.exceptions import NotConfigured
from aiofox.utils.log import logger as _module_logger

if TYPE_CHECKING:
    from aiofox.crawler import Crawler
    from aiofox.http import Request, Response

# kept as a module attribute so tests can replace the backoff sleep
_sleep = asyncio.sleep


def _retryable_exceptions() -> tuple[type[BaseException], ...]:
    """Download failures that are worth retrying.

    Besides Aiofox's own timeout / connection errors this covers the errors
    that HTTP libraries raise directly instead of wrapping them (``OSError``
    and, when installed, aiohttp connection errors).
    """
    exceptions = [
        aiofox_exceptions.TimeoutError,
        aiofox_exceptions.ConnectionError,
        OSError,  # also covers the built-in TimeoutError and ConnectionError
    ]
    try:
        import aiohttp
    except ImportError:
        pass
    else:
        exceptions.extend([aiohttp.ClientConnectionError, aiohttp.ClientPayloadError])
    return tuple(exceptions)


class RetryMiddleware:
    """Retry requests that failed with a recoverable error.

    A request is retried when the response status is in ``RETRY_HTTP_CODES``
    or the download raised one of ``EXCEPTIONS_TO_RETRY``. Every retry waits
    for an exponential backoff (``RETRY_BACKOFF_BASE`` * 2^(n-1), capped by
    ``RETRY_BACKOFF_MAX``); a ``Retry-After`` header on a 429 / 503 response
    is honored up to ``RETRY_MAX_AFTER``. Retried requests bypass the
    duplicate filter.
    """

    EXCEPTIONS_TO_RETRY = _retryable_exceptions()

    def __init__(self, crawler: Crawler) -> None:
        self.crawler = crawler
        self.settings = crawler.settings
        self.stats = crawler.stats
        self.logger = getattr(self, 'logger', None) or _module_logger

        if not self.settings.getbool('RETRY_ENABLED'):
            raise NotConfigured

        self.max_retry_times = self.settings.getint('RETRY_TIMES')
        self.retry_http_codes = {int(code) for code in self.settings.getlist('RETRY_HTTP_CODES')}
        self.priority_adjust = self.settings.getint('RETRY_PRIORITY_ADJUST')
        self.backoff_base = self.settings.getfloat('RETRY_BACKOFF_BASE')
        self.backoff_max = self.settings.getfloat('RETRY_BACKOFF_MAX')
        self.max_after = self.settings.getfloat('RETRY_MAX_AFTER')

    @classmethod
    def from_crawler(cls, crawler: Crawler) -> Self:
        return cls(crawler)

    async def process_response(self, request: Request, response: Response, spider: Any) -> Response | Request:
        if request.meta.get('dont_retry', False):
            return response
        if response.status in self.retry_http_codes:
            retry_after = None
            if response.status in (429, 503):
                retry_after = self._get_retry_after(response)
            reason = f'Http status {response.status}'
            return await self._retry(
                request, reason, spider, retry_after=retry_after,
                stats_key=f'retry/status_code_count/{response.status}',
            ) or response
        return response

    async def process_exception(self, request: Request, exception: Exception, spider: Any) -> Request | None:
        if isinstance(exception, self.EXCEPTIONS_TO_RETRY) \
                and not request.meta.get('dont_retry', False):
            exc_type = type(exception)
            return await self._retry(
                request, exc_type.__name__, spider,
                # module-qualified: aiofox's TimeoutError and the built-in one differ
                stats_key=f'retry/exception_type_count/{exc_type.__module__}.{exc_type.__name__}',
            )
        return None

    def _backoff_delay(self, retries: int, retry_after: float | None = None) -> float:
        delay = min(self.backoff_base * (2 ** (retries - 1)), self.backoff_max)
        if retry_after is not None:
            # never longer than RETRY_MAX_AFTER: a larger value is not retried at all
            delay = max(delay, retry_after)
        return delay

    async def _retry(self, request: Request, reason: str, spider: Any,
                     retry_after: float | None = None, stats_key: str | None = None) -> Request | None:
        retries = request.meta.get('retry_times', 0) + 1

        if retries <= self.max_retry_times:
            if retry_after is not None and retry_after > self.max_after:
                self.logger.warning(
                    "Gave up retrying {request}: Retry-After of {retry_after:.1f} seconds "
                    "exceeds RETRY_MAX_AFTER ({max_after:.1f})",
                    **{'request': request, 'retry_after': retry_after, 'max_after': self.max_after},
                    extra={'spider': spider},
                )
                if self.stats:
                    self.stats.inc_value('retry/max_reached', spider=spider)
                return None

            delay = self._backoff_delay(retries, retry_after)
            retryreq = request.copy()
            retryreq.meta['retry_times'] = retries
            # the original request is already in the dupefilter, and so are
            # the earlier retries
            retryreq.dont_filter = True
            retryreq.priority = request.priority + self.priority_adjust

            if self.stats:
                self.stats.inc_value('retry/count', spider=spider)
                if stats_key:
                    self.stats.inc_value(stats_key, spider=spider)

            if delay > 0:
                self.logger.debug(
                    "Retrying {request} (failed {retries} times) in {delay:.2f} seconds: {reason}",
                    **{'request': request, 'retries': retries, 'delay': delay, 'reason': reason},
                    extra={'spider': spider},
                )
                await _sleep(delay)
            else:
                self.logger.debug(
                    "Retrying {request} (failed {retries} times): {reason}",
                    **{'request': request, 'retries': retries, 'reason': reason},
                    extra={'spider': spider},
                )
            return retryreq

        if self.stats:
            self.stats.inc_value('retry/max_reached', spider=spider)
        self.logger.warning(
            "Gave up retrying {request} (failed {retries} times): {reason}",
            **{'request': request, 'retries': retries, 'reason': reason},
            extra={'spider': spider},
        )
        return None

    @staticmethod
    def _get_retry_after(response: Response) -> float | None:
        """Seconds to wait as requested by a ``Retry-After`` header, or ``None``."""
        headers = response.headers
        get = getattr(headers, 'get', None)
        if get is None:
            return None
        value = get('Retry-After')
        if value is None:
            # Playwright responses carry a plain dict with byte keys
            value = get(b'Retry-After')
        if value is None:
            return None
        if isinstance(value, (bytes, bytearray)):
            value = value.decode('utf-8', 'ignore')
        try:
            return max(0.0, float(value))
        except (TypeError, ValueError):
            pass
        try:
            retry_at = parsedate_to_datetime(value.strip())
        except (AttributeError, TypeError, ValueError):
            return None
        if retry_at.tzinfo is None:
            retry_at = retry_at.replace(tzinfo=timezone.utc)
        return max(0.0, (retry_at - datetime.now(timezone.utc)).total_seconds())

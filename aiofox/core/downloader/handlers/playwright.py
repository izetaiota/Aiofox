"""Download handler rendering pages through a pooled Playwright browser.

It serves the requests that carry ``meta["playwright"] = True``; every other
request keeps going through the HTTP handler named by ``DOWNLOAD_HANDLER``.
See :mod:`aiofox.core.downloader.browser_pool` for how contexts are reused.
"""
import asyncio
import time

from aiofox import exceptions as aiofox_exceptions
from aiofox.core.downloader.browser_pool import BrowserPool
from aiofox.utils.log import logger as _module_logger
from aiofox.utils.tools import to_bytes

# Chromium network error codes that describe a (possibly transient) network
# failure rather than a problem with the request itself
_RETRYABLE_NET_ERRORS = (
    'net::ERR_CONNECTION_RESET',
    'net::ERR_CONNECTION_CLOSED',
    'net::ERR_CONNECTION_REFUSED',
    'net::ERR_CONNECTION_ABORTED',
    'net::ERR_CONNECTION_FAILED',
    'net::ERR_NAME_NOT_RESOLVED',
    'net::ERR_TIMED_OUT',
    'net::ERR_NETWORK_CHANGED',
    'net::ERR_ADDRESS_UNREACHABLE',
    'net::ERR_SOCKET_NOT_CONNECTED',
    'net::ERR_HTTP2_PING_FAILED',
    'net::ERR_INET_DISCONNECTED',
)


def _target_closed(exc):
    """Whether Playwright reported the target (page, context or browser) as closed."""
    message = str(exc)
    return 'has been closed' in message or 'Target closed' in message


def _remaining_ms(deadline):
    return max(1, int((deadline - time.monotonic()) * 1000))


class PlaywrightDownloadHandler:

    def __init__(self, settings, crawler, pool=None):
        self.settings = settings
        self.crawler = crawler
        self.logger = getattr(self, 'logger', None) or _module_logger
        self.page_timeout_ms = int(settings.getfloat('PLAYWRIGHT_PAGE_TIMEOUT') * 1000)
        self.wait_until = settings.get('PLAYWRIGHT_WAIT_UNTIL', 'load')
        self.default_blocked_resources = frozenset(settings.getlist('PLAYWRIGHT_BLOCK_RESOURCES'))
        self.max_restarts = settings.getint('PLAYWRIGHT_MAX_RESTARTS')
        self.pool = pool if pool is not None else BrowserPool.from_settings(settings, logger=self.logger)

    @classmethod
    def from_settings(cls, settings, crawler):
        return cls(settings, crawler)

    @classmethod
    def from_crawler(cls, crawler):
        return cls.from_settings(crawler.settings, crawler)

    def blocked_resources(self, request):
        """Resource types to block for *request*.

        ``meta["playwright_block_resources"]`` overrides the
        ``PLAYWRIGHT_BLOCK_RESOURCES`` setting: ``False`` or an empty list
        blocks nothing, ``True`` blocks the default set, a list blocks those
        resource types.
        """
        override = request.meta.get('playwright_block_resources')
        if override is None:
            return self.default_blocked_resources
        if override is True:
            return self.default_blocked_resources
        if not override:
            return frozenset()
        return frozenset(override)

    async def download_request(self, request, spider):
        if request.method != 'GET':
            raise aiofox_exceptions.NotSupported(
                f"Playwright requests only support GET, got {request.method}")

        session_id = request.meta.get('session_id')
        if session_id is not None:
            session_id = str(session_id)
        blocked = self.blocked_resources(request)
        restarts = 0

        while True:
            try:
                context = await self.pool.acquire(session_id)
            except aiofox_exceptions.NotConfigured as exc:
                # one explicit error instead of one failure per request being lost in the log
                self.logger.error(
                    "Request <{method} {url}> needs Playwright, but it is not available: {hint}",
                    **{'method': request.method, 'url': request.url, 'hint': str(exc)},
                    extra={'spider': spider},
                )
                raise

            try:
                response = await self._render(context, request, blocked)
            except Exception as exc:
                # let a pending disconnect notification arrive before testing the connection
                await asyncio.sleep(0)
                if not self.pool.connected:
                    # the browser itself is gone: every context died with it
                    await self.pool.restart()
                    if restarts < self.max_restarts:
                        restarts += 1
                        self.logger.warning(
                            "Browser crashed while rendering <{method} {url}>, restarting "
                            "({done}/{max})",
                            **{'method': request.method, 'url': request.url, 'done': restarts,
                               'max': self.max_restarts},
                            extra={'spider': spider},
                        )
                        continue
                elif session_id is None or _target_closed(exc):
                    # only this page failed: get rid of its context before reusing the pool.
                    # A session context survives page errors (losing it would log the
                    # session out), unless the context itself was closed.
                    await self.pool.discard(context, session_id)
                raise self._translate_error(exc, request) from exc

            await self.pool.release(context, session_id)
            return response

    async def _render(self, context, request, blocked):
        """Load *request* in a new page of *context* and build the response."""
        page = await context.new_page()
        try:
            if blocked:
                await page.route('**/*', _route_handler(blocked))
            wait_for = request.meta.get('playwright_wait_for')
            wait_until = request.meta.get('playwright_wait_until') or self.wait_until
            # one time budget (PLAYWRIGHT_PAGE_TIMEOUT) for the navigation and the optional wait
            deadline = time.monotonic() + self.page_timeout_ms / 1000.0
            response = await page.goto(
                request.url, wait_until=wait_until, timeout=self.page_timeout_ms)
            if wait_for:
                # markup that only shows up after `load`, e.g. filled in by a late XHR
                await page.wait_for_selector(wait_for, timeout=_remaining_ms(deadline))
            status = getattr(response, 'status', None) or 200
            headers = await self._response_headers(response)
            body = (await page.content()).encode('utf-8')
            final_url = page.url
            cookies = await context.cookies()
        finally:
            await _close_page(page)

        cookies_text = [
            f"Set-Cookie: {cookie.get('name', '')}={cookie.get('value', '')}; Domain={cookie.get('domain', '')}"
            for cookie in cookies or []
        ]
        return self.di.get('response')(
            str(final_url),
            status=status,
            headers=headers,
            body=body,
            cookies=cookies_text,
            flags=['playwright'],
        )

    @staticmethod
    async def _response_headers(response):
        if response is None:
            return {}
        get_headers = getattr(response, 'headers_array', None)
        values = {}
        if callable(get_headers):
            for header in await get_headers() or []:
                name, value = header.get('name'), header.get('value', '')
                if name in values:
                    values[name] = f"{values[name]}, {value}"
                else:
                    values[name] = value
        else:
            values = dict(getattr(response, 'headers', None) or {})
        return {to_bytes(name): to_bytes(value) for name, value in values.items()}

    def _translate_error(self, exc, request):
        """Map a Playwright error to the matching Aiofox download exception."""
        if isinstance(exc, aiofox_exceptions.DownloadError):
            return exc
        message = str(exc)
        if 'Timeout' in message and 'exceeded' in message:
            return aiofox_exceptions.TimeoutError(
                f"Playwright timed out loading {request.url}: {message}")
        if any(code in message for code in _RETRYABLE_NET_ERRORS):
            return aiofox_exceptions.ConnectionError(
                f"Playwright failed to load {request.url}: {message}")
        return aiofox_exceptions.DownloadError(
            f"Playwright failed to load {request.url}: {message}")

    async def close(self):
        await self.pool.close()


async def _close_page(page):
    close = getattr(page, 'close', None)
    if not callable(close):
        return
    try:
        await close()
    except Exception:
        pass


def _route_handler(blocked):
    async def handler(route):
        if route.request.resource_type in blocked:
            await route.abort()
        else:
            await route.continue_()
    return handler

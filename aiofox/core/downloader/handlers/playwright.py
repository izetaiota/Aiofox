"""Download handler rendering pages through a pooled Playwright browser.

It serves the requests that carry ``meta["playwright"] = True``; every other
request keeps going through the HTTP handler named by ``DOWNLOAD_HANDLER``.
See :mod:`aiofox.core.downloader.browser_pool` for how contexts are reused
and :mod:`aiofox.core.downloader.playwright_actions` for the page actions.
"""
from __future__ import annotations

import asyncio
import hashlib
import os
import time

from collections.abc import Awaitable, Callable
from typing import TYPE_CHECKING, Any

from aiofox import exceptions as aiofox_exceptions
from aiofox.core.downloader.browser_pool import BrowserPool
from aiofox.core.downloader.playwright_actions import remaining_ms, run_page_actions, within_budget
from aiofox.utils.log import logger as _module_logger
from aiofox.utils.tools import to_bytes

if TYPE_CHECKING:
    from aiofox.crawler import Crawler
    from aiofox.http import Request, TextResponse
    from aiofox.settings import Settings
    from aiofox.spider import Spider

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

# a screenshot path ending with one of these is the file itself; any other is a directory
_IMAGE_SUFFIXES = ('.png', '.jpg', '.jpeg', '.webp')


def _target_closed(exc: BaseException) -> bool:
    """Whether Playwright reported the target (page, context or browser) as closed."""
    message = str(exc)
    return 'has been closed' in message or 'Target closed' in message


def _page_timeout(request: Request, default: float) -> float:
    """The time budget of *request*, in seconds: ``meta["playwright_timeout"]`` or the setting."""
    value = request.meta.get('playwright_timeout')
    if value is None:
        return default
    try:
        seconds = float(value)
    except (TypeError, ValueError):
        seconds = 0
    if seconds <= 0:
        raise ValueError(
            f"meta['playwright_timeout'] must be a number of seconds greater than 0, got {value!r}")
    return seconds


def _proxy_options(spec: Any) -> dict[str, Any] | None:
    """``meta["playwright_proxy"]`` as ``Browser.new_context(proxy=...)`` takes it."""
    if not spec:
        return None
    return {'server': spec} if isinstance(spec, str) else dict(spec)


def _cookie_list(spec: Any, url: str) -> list[dict[str, Any]]:
    """``meta["playwright_cookies"]`` as ``BrowserContext.add_cookies()`` takes it.

    A plain mapping holds cookies for *url*; a list is passed on as it is,
    each cookie naming its own ``domain`` or ``url``.
    """
    if not spec:
        return []
    if isinstance(spec, dict):
        return [{'name': str(name), 'value': str(value), 'url': url} for name, value in spec.items()]
    return [dict(cookie) for cookie in spec]


def _screenshot_file(path: str | os.PathLike[str], url: str) -> str:
    """The file a screenshot is written to.

    A *path* ending with an image extension is the file itself; any other is a
    directory, in which the file is named after a hash of *url*.
    """
    path = os.fspath(path)
    if os.path.splitext(path)[1].lower() in _IMAGE_SUFFIXES:
        return os.path.abspath(path)
    digest = hashlib.sha1(url.encode('utf-8')).hexdigest()[:16]
    return os.path.abspath(os.path.join(path, f'{digest}.png'))


class PlaywrightDownloadHandler:

    di: Any

    def __init__(self, settings: Settings, crawler: Crawler, pool: BrowserPool | None = None) -> None:
        self.settings = settings
        self.crawler = crawler
        self.logger = getattr(self, 'logger', None) or _module_logger
        self.page_timeout = settings.getfloat('PLAYWRIGHT_PAGE_TIMEOUT')
        self.wait_until = settings.get('PLAYWRIGHT_WAIT_UNTIL', 'load')
        self.default_blocked_resources = frozenset(settings.getlist('PLAYWRIGHT_BLOCK_RESOURCES'))
        self.max_restarts = settings.getint('PLAYWRIGHT_MAX_RESTARTS')
        self.pool = pool if pool is not None else BrowserPool.from_settings(settings, logger=self.logger)
        # the sessions already told that a proxy they asked for was ignored
        self._ignored_proxies: set[str] = set()

    @classmethod
    def from_settings(cls, settings: Settings, crawler: Crawler) -> PlaywrightDownloadHandler:
        return cls(settings, crawler)

    @classmethod
    def from_crawler(cls, crawler: Crawler) -> PlaywrightDownloadHandler:
        return cls.from_settings(crawler.settings, crawler)

    def blocked_resources(self, request: Request) -> frozenset[str]:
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

    async def download_request(self, request: Request, spider: Spider) -> TextResponse:
        if request.method != 'GET':
            raise aiofox_exceptions.NotSupported(
                f"Playwright requests only support GET, got {request.method}")

        session_id = request.meta.get('session_id')
        if session_id is not None:
            session_id = str(session_id)
        blocked = self.blocked_resources(request)
        cookies = _cookie_list(request.meta.get('playwright_cookies'), request.url)
        # a proxy and the cookies of a request belong to a context: sessions keep
        # the proxy they started with and take the cookies; a request without a
        # session gets a context of its own, so that neither reaches another one
        proxy = _proxy_options(request.meta.get('playwright_proxy'))
        context_kwargs = {'proxy': proxy} if proxy else None
        one_off = session_id is None and bool(cookies or proxy)
        self._warn_ignored_proxy(session_id, proxy, request, spider)
        restarts = 0

        while True:
            try:
                context = await self.pool.acquire(session_id, context_kwargs, one_off=one_off)
            except aiofox_exceptions.NotConfigured as exc:
                # one explicit error instead of one failure per request being lost in the log
                self.logger.error(
                    "Request <{method} {url}> needs Playwright, but it is not available: {hint}",
                    **{'method': request.method, 'url': request.url, 'hint': str(exc)},
                    extra={'spider': spider},
                )
                raise

            try:
                if cookies:
                    await context.add_cookies(cookies)
                response = await self._render(context, request, blocked)
            except asyncio.CancelledError:
                if session_id is None:
                    await self.pool.discard(context, session_id)
                raise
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

    def _warn_ignored_proxy(self, session_id: str | None, proxy: dict[str, Any] | None,
                            request: Request, spider: Spider) -> None:
        """Say it once when a session asks for another proxy than the one it started with."""
        if session_id is None:
            return
        options = self.pool.context_options(session_id)
        if options is None or options.get('proxy') == proxy or session_id in self._ignored_proxies:
            return
        self._ignored_proxies.add(session_id)
        self.logger.warning(
            "Session {session} keeps the proxy it started with; ignoring the proxy of "
            "<{method} {url}>",
            **{'session': session_id, 'method': request.method, 'url': request.url},
            extra={'spider': spider},
        )

    async def _render(self, context: Any, request: Request, blocked: frozenset[str]) -> TextResponse:
        """Load *request* in a new page of *context* and build the response."""
        page = await context.new_page()
        try:
            if blocked:
                await page.route('**/*', _route_handler(blocked))
            wait_for = request.meta.get('playwright_wait_for')
            wait_until = request.meta.get('playwright_wait_until') or self.wait_until
            # one time budget for the navigation, the wait, the page actions and the screenshot
            budget_ms = int(_page_timeout(request, self.page_timeout) * 1000)
            deadline = time.monotonic() + budget_ms / 1000.0
            response = await page.goto(
                request.url, wait_until=wait_until, timeout=budget_ms)
            if wait_for:
                # markup that only shows up after `load`, e.g. filled in by a late XHR
                await page.wait_for_selector(wait_for, timeout=remaining_ms(deadline))
            action = request.meta.get('playwright_page_action')
            if action:
                await run_page_actions(page, action, deadline)
            await self._screenshot(page, request, deadline)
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

    async def _screenshot(self, page: Any, request: Request, deadline: float) -> None:
        """Take the screenshot the request asked for, if any.

        ``meta["playwright_screenshot"]`` (``True``, or options of
        ``Page.screenshot()``) puts the image in the response meta, under the
        same key. ``meta["playwright_screenshot_path"]`` names the file to
        write, or a directory in which the file is named after a hash of the
        URL; the file written ends up in ``meta["playwright_screenshot_file"]``.
        """
        options = request.meta.get('playwright_screenshot')
        path = request.meta.get('playwright_screenshot_path')
        if not options and not path:
            return
        kwargs = dict(options) if isinstance(options, dict) else {}
        target = _screenshot_file(path, request.url) if path else None
        if target:
            os.makedirs(os.path.dirname(target), exist_ok=True)
            kwargs['path'] = target
        image = await within_budget(page.screenshot(**kwargs), deadline)
        if options:
            # the response shares the meta of its request
            request.meta['playwright_screenshot'] = image
        if target:
            request.meta['playwright_screenshot_file'] = target

    @staticmethod
    async def _response_headers(response: Any) -> dict[bytes, bytes]:
        if response is None:
            return {}
        get_headers = getattr(response, 'headers_array', None)
        values: dict[str, str] = {}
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

    def _translate_error(self, exc: Exception, request: Request) -> aiofox_exceptions.DownloadError:
        """Map a Playwright error to the matching Aiofox download exception."""
        if isinstance(exc, aiofox_exceptions.TimeoutError):
            # the budget ran out during an action or a screenshot: name the page
            return aiofox_exceptions.TimeoutError(
                f"Playwright timed out loading {request.url}: {exc}")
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

    async def close(self) -> None:
        await self.pool.close()


async def _close_page(page: Any) -> None:
    close = getattr(page, 'close', None)
    if not callable(close):
        return
    try:
        await close()
    except Exception:
        pass


def _route_handler(blocked: frozenset[str]) -> Callable[[Any], Awaitable[None]]:
    async def handler(route: Any) -> None:
        if route.request.resource_type in blocked:
            await route.abort()
        else:
            await route.continue_()
    return handler

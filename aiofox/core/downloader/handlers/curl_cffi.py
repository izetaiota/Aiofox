from __future__ import annotations

import random

from typing import TYPE_CHECKING, Any, cast

from curl_cffi.requests import AsyncSession

from aiofox.core.downloader.handlers._errors import raise_download_error
from aiofox.core.downloader.handlers._utils import redact_proxy, request_headers
from aiofox.utils.headers import delete_header, get_header, names

if TYPE_CHECKING:
    from aiofox.crawler import Crawler
    from aiofox.http import Request, TextResponse
    from aiofox.settings import Settings
    from aiofox.spider import Spider


class CurlCffiDownloadHandler:
    """Downloads with curl_cffi, keeping the connections open between requests.

    One session serves the whole crawl (``DOWNLOAD_KEEP_ALIVE = False`` gives
    every request a session of its own); everything else goes with the request,
    the proxy, the browser to impersonate and the cookies included, of which
    the session keeps none.

    The browser imitated is ``meta["impersonate"]``, else ``CURL_IMPERSONATE``,
    else, with ``TLS_CIPHERS`` on, one of the browsers below picked at random.

    A request that imitates a browser goes with that browser's ``User-Agent``
    and client hints (``CURL_IMPERSONATE_USER_AGENT``): those of the request
    are left out, since a user agent of its own would not go with the
    browser's TLS fingerprint. curl_cffi sends the browser's for a request
    that carries none.
    """

    logger: Any
    di: Any

    def __init__(self, settings: Settings, crawler: Crawler) -> None:
        self.settings = settings
        self.crawler = crawler
        self.keep_alive = settings.getbool('DOWNLOAD_KEEP_ALIVE')
        self.verify = settings.getbool('DOWNLOAD_TLS_VERIFY')
        self._warned_no_verify = False
        # made on the first request, inside the running loop; explicit proxies use a
        # session with trust_env=False so NO_PROXY does not bypass meta['proxy']
        self._session: AsyncSession | None = None
        self._proxy_session: AsyncSession | None = None
        # the browsers CURL_IMPERSONATE names, none or one or several
        self.impersonate = self._impersonate(settings.get('CURL_IMPERSONATE'))
        # whether a request that imitates a browser goes with the browser's own User-Agent
        self.browser_user_agent = settings.getbool('CURL_IMPERSONATE_USER_AGENT', True)
        self.browsers = [
            "chrome99",
            "chrome100",
            "chrome101",
            "chrome104",
            "chrome107",
            "chrome110",
            # "chrome116",
            "chrome99_android",
            "edge99",
            "edge101",
            # "ff91esr",
            # "ff95",
            # "ff98",
            # "ff100",
            # "ff102",
            # "ff109",
            # "ff117",
            "safari15_3",
            "safari15_5",
        ]

    @classmethod
    def from_settings(cls, settings: Settings, crawler: Crawler) -> CurlCffiDownloadHandler:
        return cls(settings, crawler)

    @classmethod
    def from_crawler(cls, crawler: Crawler) -> CurlCffiDownloadHandler:
        return cls.from_settings(crawler.settings, crawler)

    @staticmethod
    def _impersonate(value: Any) -> list[str]:
        """The browsers a ``CURL_IMPERSONATE`` value names: none, one, or several (a request picks one)."""
        if not value:
            return []
        if isinstance(value, str):
            return [value]
        return [str(name) for name in value]

    def _browser_to_imitate(self, request: Request) -> str | None:
        """The browser *request* imitates: ``meta["impersonate"]``, else ``CURL_IMPERSONATE``, else
        with ``TLS_CIPHERS`` on one of ``browsers`` at random. ``meta["impersonate"] = False``: none."""
        choice = request.meta.get('impersonate')
        if choice is None:
            choice = self.impersonate or (
                self.browsers if request.meta.get('TLS_CIPHERS') or self.settings.get('TLS_CIPHERS') else [])
        if not choice:
            return None
        return random.choice(choice) if isinstance(choice, list) else str(choice)

    def _user_agent_of_the_browser(self, request: Request) -> bool:
        """Whether the browser *request* imitates supplies its ``User-Agent``:
        ``meta["impersonate_user_agent"]``, else ``CURL_IMPERSONATE_USER_AGENT``."""
        choice = request.meta.get('impersonate_user_agent')
        return self.browser_user_agent if choice is None else bool(choice)

    @staticmethod
    def _leave_headers_to_the_browser(headers: Any) -> bool:
        """Take the ``User-Agent`` and the client hints (``sec-ch-ua*``) out of
        *headers*, for curl_cffi to send the imitated browser's own; whether a
        user agent was there."""
        had_one = get_header(headers, 'User-Agent') is not None
        for name in names(headers):
            if name == 'user-agent' or name.startswith('sec-ch-ua'):
                delete_header(headers, name)
        return had_one

    async def download_request(self, request: Request, spider: Spider) -> TextResponse:
        if not self.verify and not self._warned_no_verify:
            self._warned_no_verify = True
            self.logger.warning('TLS certificate verification is off (DOWNLOAD_TLS_VERIFY = False)')
        browser = self._browser_to_imitate(request)
        if browser and self._user_agent_of_the_browser(request):
            # the browser's own User-Agent and client hints go with its TLS fingerprint; those of
            # the request (USER_AGENT, DEFAULT_HEADERS, its own) would not. Everything else goes
            if self._leave_headers_to_the_browser(request.headers):
                self.logger.debug(f"the User-Agent of {browser} goes with {request.url}, not the one "
                                  f"the request had (meta['impersonate_user_agent'] = False keeps it)")
        session_kwargs: dict[str, Any] = {
            'timeout': self.settings.get('DOWNLOAD_TIMEOUT'),
            'cookies': dict(request.cookies),
            'headers': request_headers(request),
            # the redirect middleware turns this off to see the 3xx responses itself
            'allow_redirects': request.meta.get('allow_redirects', True),
            'data': request.body,
            'json': request.json,
            'verify': self.verify,
            # cookies belong to the request and to the cookies middleware: the session keeps none
            'discard_cookies': True,
        }
        if browser:
            session_kwargs['impersonate'] = browser

        explicit_proxy = bool(request.meta.get("proxy"))
        if explicit_proxy:
            session_kwargs['proxies'] = {
                'http': request.meta["proxy"],
                'https': request.meta["proxy"]
            }
            self.logger.debug(f"use {redact_proxy(request.meta['proxy'])} crawling: {request.url}")

        try:
            # curl_cffi types the method as a literal: a request may carry any method name
            method = cast(Any, request.method)
            if self.keep_alive:
                if explicit_proxy:
                    if self._proxy_session is None:
                        self._proxy_session = AsyncSession(trust_env=False)
                    session = self._proxy_session
                else:
                    if self._session is None:
                        self._session = AsyncSession()
                    session = self._session
                response = await session.request(method, request.url, **session_kwargs)
            else:
                async with AsyncSession(trust_env=not explicit_proxy) as session:
                    response = await session.request(method, request.url, **session_kwargs)
            content = response.content
        except Exception as e:
            raise_download_error(e, request, self.logger)

        return self.di.get("response")(
            str(response.url),
            status=response.status_code,
            headers=response.headers,
            body=content,
            cookies=response.cookies,
            _response=response)

    async def close(self) -> None:
        session, self._session = self._session, None
        proxy_session, self._proxy_session = self._proxy_session, None
        for client in (session, proxy_session):
            if client is not None:
                await client.close()

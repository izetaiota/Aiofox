from __future__ import annotations

import random

from typing import TYPE_CHECKING, Any, cast

from curl_cffi.requests import AsyncSession

from aiofox.core.downloader.handlers._errors import raise_download_error
from aiofox.core.downloader.handlers._utils import request_headers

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
    """

    logger: Any
    di: Any

    def __init__(self, settings: Settings, crawler: Crawler) -> None:
        self.settings = settings
        self.crawler = crawler
        self.keep_alive = settings.getbool('DOWNLOAD_KEEP_ALIVE')
        self.verify = settings.getbool('DOWNLOAD_TLS_VERIFY')
        self._warned_no_verify = False
        # made on the first request, inside the running loop
        self._session: AsyncSession | None = None
        # the browsers CURL_IMPERSONATE names, none or one or several
        self.impersonate = self._impersonate(settings.get('CURL_IMPERSONATE'))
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

    async def download_request(self, request: Request, spider: Spider) -> TextResponse:
        if not self.verify and not self._warned_no_verify:
            self._warned_no_verify = True
            self.logger.warning('TLS certificate verification is off (DOWNLOAD_TLS_VERIFY = False)')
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

        browser = self._browser_to_imitate(request)
        if browser:
            session_kwargs['impersonate'] = browser

        if request.meta.get("proxy"):
            session_kwargs['proxies'] = {
                'http': request.meta["proxy"],
                'https': request.meta["proxy"]
            }
            self.logger.debug(f"use {request.meta['proxy']} crawling: {request.url}")

        try:
            # curl_cffi types the method as a literal: a request may carry any method name
            method = cast(Any, request.method)
            if self.keep_alive:
                if self._session is None:
                    self._session = AsyncSession()
                response = await self._session.request(method, request.url, **session_kwargs)
            else:
                async with AsyncSession() as session:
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
        if session is not None:
            await session.close()

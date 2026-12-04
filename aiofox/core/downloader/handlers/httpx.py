from __future__ import annotations

import asyncio
import ssl
import httpx

from typing import TYPE_CHECKING, Any

from anti_header import Headers
from anti_useragent.utils.cipers import generate_cipher

from aiofox.core.downloader.handlers._errors import raise_download_error

if TYPE_CHECKING:
    from aiofox.crawler import Crawler
    from aiofox.http import Request, TextResponse
    from aiofox.settings import Settings
    from aiofox.spider import Spider


class HttpxDownloadHandler:

    logger: Any
    di: Any

    def __init__(self, settings: Settings, crawler: Crawler) -> None:
        self.settings = settings
        self.crawler = crawler
        self.context: ssl.SSLContext | None = None

    @classmethod
    def from_settings(cls, settings: Settings, crawler: Crawler) -> HttpxDownloadHandler:
        return cls(settings, crawler)

    @classmethod
    def from_crawler(cls, crawler: Crawler) -> HttpxDownloadHandler:
        return cls.from_settings(crawler.settings, crawler)

    async def download_request(self, request: Request, spider: Spider) -> TextResponse:
        headers = request.headers
        if isinstance(headers, Headers):
            headers = headers.to_unicode_dict()
        httpx_client_session: dict[str, Any] = {}

        # Configure TLS settings if needed
        if request.meta.get('TLS_CIPHERS') or self.settings.get('TLS_CIPHERS'):
            try:
                self.context = ssl.create_default_context()
                self.context.set_ciphers(generate_cipher())
                httpx_client_session['verify'] = self.context
            except Exception as e:
                self.logger.warning(f"Error configuring TLS for {request.url}: {str(e)}")

        # Configure proxy if specified (httpx >= 0.28 uses `proxy` or `mounts`)
        proxy = request.meta.get("proxy")
        if proxy:
            if isinstance(proxy, dict):
                httpx_client_session['mounts'] = {
                    scheme: httpx.AsyncHTTPTransport(proxy=url) if isinstance(url, str) else url
                    for scheme, url in proxy.items()
                }
            else:
                httpx_client_session['proxy'] = proxy
            self.logger.debug(f"Using proxy {proxy} for: {request.url}")

        if request.cookies:
            httpx_client_session['cookies'] = dict(request.cookies)

        # Prepare request arguments
        session_kwargs = {
            'timeout': self.settings.get('DOWNLOAD_TIMEOUT'),
            'headers': headers,
            # the redirect middleware turns this off to see the 3xx responses itself
            'follow_redirects': request.meta.get('allow_redirects', True),
        }
        if request.json is not None:
            session_kwargs['json'] = request.json
        elif request.body:
            if isinstance(request.body, dict):
                session_kwargs['data'] = request.body
            else:
                session_kwargs['content'] = request.body

        try:
            async with httpx.AsyncClient(**httpx_client_session) as session:
                response = await session.request(request.method, request.url, **session_kwargs)
                content = await response.aread()

            return self.di.get("response")(
                str(response.url),
                status=response.status_code,
                headers=response.headers,
                body=content,
                cookies=response.cookies,
                _response=response)

        except Exception as e:
            raise_download_error(e, request, self.logger)

    async def close(self) -> None:
        await asyncio.sleep(0.1)

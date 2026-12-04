from __future__ import annotations

import asyncio
import ssl
import aiohttp
import ujson

from typing import TYPE_CHECKING, Any

from anti_header import Headers
from anti_useragent.utils.cipers import generate_cipher

from aiofox.core.downloader.handlers._errors import raise_download_error

if TYPE_CHECKING:
    from aiofox.crawler import Crawler
    from aiofox.http import Request, TextResponse
    from aiofox.settings import Settings
    from aiofox.spider import Spider


class AioHttpDownloadHandler:

    logger: Any
    di: Any

    def __init__(self, settings: Settings, crawler: Crawler) -> None:
        self.settings = settings
        self.crawler = crawler
        self.session_stats = self.settings.getbool("REQUESTS_SESSION_STATS", False)
        self.session: aiohttp.ClientSession | None = None
        self.context: ssl.SSLContext | None = None

    def _build_timeout(self, timeout_val: Any = None) -> aiohttp.ClientTimeout:
        if isinstance(timeout_val, aiohttp.ClientTimeout):
            return timeout_val
        total = 20 if timeout_val is None else timeout_val
        return aiohttp.ClientTimeout(total=total)

    def _create_persistent_session(self) -> aiohttp.ClientSession:
        return aiohttp.ClientSession(
            timeout=self._build_timeout(self.settings.get('DOWNLOAD_TIMEOUT', 20)),
            trust_env=True,
            json_serialize=ujson.dumps,
            connector=aiohttp.TCPConnector(
                ssl=False,
                limit=1000,
                force_close=True,
                use_dns_cache=False,
                limit_per_host=200,
                enable_cleanup_closed=True,
            ),
        )

    @classmethod
    def from_settings(cls, settings: Settings, crawler: Crawler) -> AioHttpDownloadHandler:
        return cls(settings, crawler)

    @classmethod
    def from_crawler(cls, crawler: Crawler) -> AioHttpDownloadHandler:
        return cls.from_settings(crawler.settings, crawler)

    async def download_request(self, request: Request, spider: Spider) -> TextResponse:
        session_kwargs = {
            'timeout': self._build_timeout(self.settings.get('DOWNLOAD_TIMEOUT', 20)),
            'cookies': dict(request.cookies),
            # the redirect middleware turns this off to see the 3xx responses itself
            'allow_redirects': request.meta.get('allow_redirects', True),
        }
        if request.json is not None:
            session_kwargs['json'] = request.json
        elif request.body:
            session_kwargs['data'] = request.body

        headers = request.headers
        if isinstance(headers, Headers):
            headers = headers.to_unicode_dict()
        session_kwargs['headers'] = headers

        if request.meta.get('TLS_CIPHERS') or self.settings.get('TLS_CIPHERS'):
            self.context = ssl.create_default_context()
            self.context.set_ciphers(generate_cipher())
            session_kwargs['ssl'] = self.context

        if request.meta.get("proxy"):
            session_kwargs["proxy"] = request.meta['proxy']
            self.logger.debug(f"use {request.meta['proxy']} crawling: {request.url}")

        try:
            if self.session_stats:
                if self.session is None or self.session.closed:
                    self.session = self._create_persistent_session()
                async with self.session.request(request.method, request.url, **session_kwargs) as response:
                    content = await response.read()
            else:
                async with aiohttp.ClientSession(
                    timeout=self._build_timeout(self.settings.get('DOWNLOAD_TIMEOUT', 20)),
                    trust_env=True,
                    json_serialize=ujson.dumps,
                    connector=aiohttp.TCPConnector(ssl=False),
                ) as session:
                    async with session.request(request.method, request.url, **session_kwargs) as response:
                        content = await response.read()
        except Exception as e:
            raise_download_error(e, request, self.logger)

        return self.di.get("response")(
            str(response.url),
            status=response.status,
            headers=response.headers,
            body=content,
            cookies=response.cookies,
            _response=response)

    async def close(self) -> None:
        if self.session is not None and not self.session.closed:
            await self.session.close()

        # Wait 250 ms for the underlying SSL connections to close
        # https://docs.aiohttp.org/en/latest/client_advanced.html#graceful-shutdown
        await asyncio.sleep(0.250)

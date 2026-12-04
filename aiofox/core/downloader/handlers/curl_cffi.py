from __future__ import annotations

import asyncio
import random

from typing import TYPE_CHECKING, Any

from curl_cffi.requests import AsyncSession

from anti_header import Headers

from aiofox.core.downloader.handlers._errors import raise_download_error

if TYPE_CHECKING:
    from aiofox.crawler import Crawler
    from aiofox.http import Request, TextResponse
    from aiofox.settings import Settings
    from aiofox.spider import Spider


class CurlCffiDownloadHandler:

    logger: Any
    di: Any

    def __init__(self, settings: Settings, crawler: Crawler) -> None:
        self.settings = settings
        self.crawler = crawler
        self.context = None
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

    async def download_request(self, request: Request, spider: Spider) -> TextResponse:
        headers = request.headers
        if isinstance(headers, Headers):
            headers = headers.to_unicode_dict()
        session_kwargs = {
            'timeout': self.settings.get('DOWNLOAD_TIMEOUT'),
            'cookies': dict(request.cookies),
            'headers': headers,
            # the redirect middleware turns this off to see the 3xx responses itself
            'allow_redirects': request.meta.get('allow_redirects', True),
            "data": request.body,
            "json": request.json
        }

        if request.meta.get('TLS_CIPHERS') or self.settings.get('TLS_CIPHERS'):
            session_kwargs['impersonate'] = random.choice(self.browsers)

        if request.meta.get("proxy"):
            session_kwargs['proxies'] = {
                'http': request.meta["proxy"],
                'https': request.meta["proxy"]
            }
            self.logger.debug(f"use {request.meta['proxy']} crawling: {request.url}")
        
        try:
            async with AsyncSession() as session:
                response = await session.request(request.method, request.url, **session_kwargs)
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
        await asyncio.sleep(0.1)

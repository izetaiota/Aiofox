from __future__ import annotations

import asyncio

from typing import TYPE_CHECKING, Any

import pyhttpx

from anti_header import Headers

from aiofox.core.downloader.handlers._errors import raise_download_error

if TYPE_CHECKING:
    from aiofox.crawler import Crawler
    from aiofox.http import Request, TextResponse
    from aiofox.settings import Settings
    from aiofox.spider import Spider


class PyHttpxDownloadHandler:

    logger: Any
    di: Any

    def __init__(self, settings: Settings, crawler: Crawler) -> None:
        self.settings = settings
        self.crawler = crawler
        self.context = None

    @classmethod
    def from_settings(cls, settings: Settings, crawler: Crawler) -> PyHttpxDownloadHandler:
        return cls(settings, crawler)

    @classmethod
    def from_crawler(cls, crawler: Crawler) -> PyHttpxDownloadHandler:
        return cls.from_settings(crawler.settings, crawler)

    async def download_request(self, request: Request, spider: Spider) -> TextResponse:
        headers = request.headers
        if isinstance(headers, Headers):
            headers = headers.to_unicode_dict()
        pyhttpx_client_session = {
            'timeout': self.settings.get('DOWNLOAD_TIMEOUT'),
            'cookies': dict(request.cookies),
            'headers': headers,
            # the redirect middleware turns this off to see the 3xx responses itself
            'allow_redirects': request.meta.get('allow_redirects', True),
            "data": request.body,
            "json": request.json
        }

        if request.meta.get("proxy"):
            pyhttpx_client_session['proxies'] = {'https': request.meta["proxy"]}
            self.logger.debug(f"use {request.meta['proxy']} crawling: {request.url}")
        
        session_args = {'http2': True}
        try:
            with pyhttpx.HttpSession(**session_args) as session:
                response = await asyncio.to_thread(session.request, request.method, request.url, **pyhttpx_client_session)
        except Exception as e:
            raise_download_error(e, request, self.logger)

        return self.di.get("response")(
            str(request.url),
            status=response.status_code,
            headers=response.headers,
            body=response.content,
            cookies=response.cookies,
            _response=response)

    async def close(self) -> None:
        await asyncio.sleep(0.1)

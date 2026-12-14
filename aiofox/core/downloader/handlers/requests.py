from __future__ import annotations

import asyncio
import ssl

from typing import TYPE_CHECKING, Any

import requests
from requests.adapters import HTTPAdapter

from aiofox.core.downloader.handlers._errors import raise_download_error
from aiofox.core.downloader.handlers._utils import cipher_context, redact_proxy, request_headers

if TYPE_CHECKING:
    from aiofox.crawler import Crawler
    from aiofox.http import Request, TextResponse
    from aiofox.settings import Settings
    from aiofox.spider import Spider


class _CipherAdapter(HTTPAdapter):
    """HTTPAdapter mounting a per-session SSLContext without mutating urllib3 globals."""

    def __init__(self, ssl_context: ssl.SSLContext, **kwargs: Any) -> None:
        self._ssl_context = ssl_context
        super().__init__(**kwargs)

    def init_poolmanager(self, connections: int, maxsize: int, block: bool = False, **pool_kwargs: Any) -> Any:
        pool_kwargs['ssl_context'] = self._ssl_context
        return super().init_poolmanager(connections, maxsize, block=block, **pool_kwargs)

    def proxy_manager_for(self, proxy: str, **proxy_kwargs: Any) -> Any:
        proxy_kwargs['ssl_context'] = self._ssl_context
        return super().proxy_manager_for(proxy, **proxy_kwargs)


class RequestsDownloadHandler:
    """Downloads with requests, in worker threads.

    A session is lent to one request at a time and kept for the requests that
    follow, so requests that come one after the other share its connections
    whatever worker thread they run on. The cookies go with the request, and
    the jar is emptied when the request is over. ``DOWNLOAD_KEEP_ALIVE = False``
    gives every request a session of its own. The proxy, the headers, the
    cookies, the timeout and the TLS verification go with the request.
    """

    logger: Any
    di: Any

    # sessions kept for the requests to come; a busier moment makes more, closed once over
    IDLE_LIMIT = 4

    def __init__(self, settings: Settings, crawler: Crawler) -> None:
        self.settings = settings
        self.crawler = crawler
        self.keep_alive = settings.getbool('DOWNLOAD_KEEP_ALIVE')
        self.verify = settings.getbool('DOWNLOAD_TLS_VERIFY')
        self._warned_no_verify = False
        # the sessions waiting for a request, and every one made and not closed yet
        self._idle: list[requests.Session] = []
        self._sessions: list[requests.Session] = []
        self._in_use: set[requests.Session] = set()
        self._closed = False

    @classmethod
    def from_settings(cls, settings: Settings, crawler: Crawler) -> RequestsDownloadHandler:
        return cls(settings, crawler)

    @classmethod
    def from_crawler(cls, crawler: Crawler) -> RequestsDownloadHandler:
        return cls.from_settings(crawler.settings, crawler)

    def _take(self, use_ciphers: bool = False) -> tuple[requests.Session, bool]:
        """A session for a request, and whether it is kept afterwards."""
        if not self.keep_alive or use_ciphers:
            session = requests.Session()
            if use_ciphers:
                ctx = cipher_context(self.logger, verify=self.verify)
                if ctx is not None:
                    session.mount('https://', _CipherAdapter(ctx))
            self._in_use.add(session)
            return session, False
        if self._idle:
            session = self._idle.pop()
            self._in_use.add(session)
            return session, True
        session = requests.Session()
        self._sessions.append(session)
        self._in_use.add(session)
        return session, True

    def _give_back(self, session: requests.Session, keep: bool) -> None:
        """The session of a request that is over: kept for the next ones, or closed."""
        self._in_use.discard(session)
        if keep and not self._closed and len(self._idle) < self.IDLE_LIMIT:
            self._idle.append(session)
            return
        session.close()
        if session in self._sessions:
            self._sessions.remove(session)

    def _send(self, session: requests.Session, method: str, url: str,
              request_kwargs: dict[str, Any]) -> requests.Response:
        """One request, in the worker thread."""
        try:
            return session.request(method, url, **request_kwargs)
        finally:
            # cookies belong to the request and to the cookies middleware, not to the session
            session.cookies.clear()

    async def download_request(self, request: Request, spider: Spider) -> TextResponse:
        if not self.verify and not self._warned_no_verify:
            self._warned_no_verify = True
            self.logger.warning('TLS certificate verification is off (DOWNLOAD_TLS_VERIFY = False)')
            urllib3: Any = requests.packages.urllib3  # type: ignore[attr-defined]
            urllib3.disable_warnings(urllib3.exceptions.InsecureRequestWarning)
        request_kwargs: dict[str, Any] = {
            'timeout': self.settings.get('DOWNLOAD_TIMEOUT'),
            'cookies': dict(request.cookies),
            'headers': request_headers(request),
            'allow_redirects': request.meta.get("allow_redirects", True),
            'verify': self.verify,
            "data": request.body,
            "json": request.json,
        }

        use_ciphers = bool(request.meta.get('TLS_CIPHERS') or self.settings.get('TLS_CIPHERS'))

        if request.meta.get("proxy"):
            request_kwargs['proxies'] = {
                'http': request.meta["proxy"],
                'https': request.meta["proxy"]
            }
            self.logger.debug(f"use {redact_proxy(request.meta['proxy'])} crawling: {request.url}")

        session, keep = self._take(use_ciphers=use_ciphers)
        try:
            response = await asyncio.to_thread(self._send, session, request.method, request.url, request_kwargs)
        except Exception as e:
            raise_download_error(e, request, self.logger)
        finally:
            self._give_back(session, keep)

        return self.di.get("response")(
            str(response.url),
            status=response.status_code,
            headers=response.headers,
            body=response.content,
            cookies=response.cookies,
            _response=response)

    async def close(self) -> None:
        self._closed = True
        idle, self._idle = self._idle, []
        self._sessions = [s for s in self._sessions if s in self._in_use]
        for session in idle:
            session.close()

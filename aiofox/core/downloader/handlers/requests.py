from __future__ import annotations

import asyncio
import warnings

from typing import TYPE_CHECKING, Any

import requests

from anti_useragent.utils.cipers import generate_cipher

from aiofox.core.downloader.handlers._errors import raise_download_error
from aiofox.core.downloader.handlers._utils import request_headers

if TYPE_CHECKING:
    from aiofox.crawler import Crawler
    from aiofox.http import Request, TextResponse
    from aiofox.settings import Settings
    from aiofox.spider import Spider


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
        self._closed = False

    @classmethod
    def from_settings(cls, settings: Settings, crawler: Crawler) -> RequestsDownloadHandler:
        return cls(settings, crawler)

    @classmethod
    def from_crawler(cls, crawler: Crawler) -> RequestsDownloadHandler:
        return cls.from_settings(crawler.settings, crawler)

    def _take(self) -> tuple[requests.Session, bool]:
        """A session for a request, and whether it is kept afterwards."""
        if not self.keep_alive:
            return requests.Session(), False
        if self._idle:
            return self._idle.pop(), True
        session = requests.Session()
        self._sessions.append(session)
        return session, True

    def _give_back(self, session: requests.Session, keep: bool) -> None:
        """The session of a request that is over: kept for the next ones, or closed."""
        if keep and not self._closed and len(self._idle) < self.IDLE_LIMIT:
            self._idle.append(session)
            return
        session.close()
        if session in self._sessions:
            self._sessions.remove(session)

    def _send(self, session: requests.Session, method: str, url: str,
              request_kwargs: dict[str, Any]) -> requests.Response:
        """One request, in the worker thread; urllib3's warning about the
        disabled verification is not repeated: the handler said it once."""
        try:
            # requests.packages.urllib3 is urllib3 itself, filed under another name
            urllib3: Any = requests.packages.urllib3  # type: ignore[attr-defined]
            with warnings.catch_warnings():
                warnings.simplefilter('ignore', urllib3.exceptions.InsecureRequestWarning)
                return session.request(method, url, **request_kwargs)
        finally:
            # cookies belong to the request and to the cookies middleware, not to the session
            session.cookies.clear()

    async def download_request(self, request: Request, spider: Spider) -> TextResponse:
        if not self.verify and not self._warned_no_verify:
            self._warned_no_verify = True
            self.logger.warning('TLS certificate verification is off (DOWNLOAD_TLS_VERIFY = False)')
        request_kwargs: dict[str, Any] = {
            'timeout': self.settings.get('DOWNLOAD_TIMEOUT'),
            'cookies': dict(request.cookies),
            'headers': request_headers(request),
            'allow_redirects': request.meta.get("allow_redirects", True),
            'verify': self.verify,
            "data": request.body,
            "json": request.json,
        }

        if request.meta.get('TLS_CIPHERS') or self.settings.get('TLS_CIPHERS'):
            requests.adapters.DEFAULT_RETRIES = 10
            # requests.packages.urllib3 is urllib3 itself, filed under another name
            urllib3: Any = requests.packages.urllib3  # type: ignore[attr-defined]
            urllib3.disable_warnings()
            cipers_real = generate_cipher()
            self.logger.debug(cipers_real)
            urllib3.util.ssl_.DEFAULT_CIPHERS = cipers_real

        if request.meta.get("proxy"):
            request_kwargs['proxies'] = {
                'http': request.meta["proxy"],
                'https': request.meta["proxy"]
            }
            self.logger.debug(f"use {request.meta['proxy']} crawling: {request.url}")

        session, keep = self._take()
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
        sessions, self._sessions = self._sessions, []
        self._idle.clear()
        for session in sessions:
            session.close()

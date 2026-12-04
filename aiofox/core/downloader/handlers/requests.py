from __future__ import annotations

import asyncio
import threading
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

    Every thread gets a session of its own, with its connection pool:
    ``DOWNLOAD_KEEP_ALIVE = False`` gives every request a session of its own
    instead. The proxy, the headers, the cookies, the timeout and the TLS
    verification go with the request.
    """

    logger: Any
    di: Any

    def __init__(self, settings: Settings, crawler: Crawler) -> None:
        self.settings = settings
        self.crawler = crawler
        self.keep_alive = settings.getbool('DOWNLOAD_KEEP_ALIVE')
        self.verify = settings.getbool('DOWNLOAD_TLS_VERIFY')
        self._warned_no_verify = False
        self._local = threading.local()
        # every session made, for close()
        self._sessions: list[requests.Session] = []
        self._lock = threading.Lock()

    @classmethod
    def from_settings(cls, settings: Settings, crawler: Crawler) -> RequestsDownloadHandler:
        return cls(settings, crawler)

    @classmethod
    def from_crawler(cls, crawler: Crawler) -> RequestsDownloadHandler:
        return cls.from_settings(crawler.settings, crawler)

    def _session(self) -> requests.Session:
        """This thread's session, made when it has none."""
        session = getattr(self._local, 'session', None)
        if session is None:
            session = requests.Session()
            self._local.session = session
            with self._lock:
                self._sessions.append(session)
        return session

    def _send(self, method: str, url: str, request_kwargs: dict[str, Any]) -> requests.Response:
        """One request, in the worker thread; urllib3's warning about the
        disabled verification is not repeated: the handler said it once."""
        if not self.keep_alive:
            with requests.Session() as session:
                return self._request(session, method, url, request_kwargs)
        session = self._session()
        try:
            return self._request(session, method, url, request_kwargs)
        finally:
            # cookies belong to the request and to the cookies middleware, not to the thread
            session.cookies.clear()

    def _request(self, session: requests.Session, method: str, url: str,
                 request_kwargs: dict[str, Any]) -> requests.Response:
        # requests.packages.urllib3 is urllib3 itself, filed under another name
        urllib3: Any = requests.packages.urllib3  # type: ignore[attr-defined]
        with warnings.catch_warnings():
            warnings.simplefilter('ignore', urllib3.exceptions.InsecureRequestWarning)
            return session.request(method, url, **request_kwargs)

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

        try:
            response = await asyncio.to_thread(self._send, request.method, request.url, request_kwargs)
        except Exception as e:
            raise_download_error(e, request, self.logger)

        return self.di.get("response")(
            str(response.url),
            status=response.status_code,
            headers=response.headers,
            body=response.content,
            cookies=response.cookies,
            _response=response)

    async def close(self) -> None:
        with self._lock:
            sessions, self._sessions = list(self._sessions), []
        for session in sessions:
            session.close()

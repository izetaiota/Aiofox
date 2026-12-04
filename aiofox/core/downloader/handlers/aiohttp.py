from __future__ import annotations

import asyncio
import ssl
import aiohttp
import ujson

from typing import TYPE_CHECKING, Any

from aiofox.core.downloader.handlers._errors import raise_download_error
from aiofox.core.downloader.handlers._utils import cipher_context, cipher_index, request_headers

if TYPE_CHECKING:
    from aiofox.crawler import Crawler
    from aiofox.http import Request, TextResponse
    from aiofox.settings import Settings
    from aiofox.spider import Spider


class AioHttpDownloadHandler:
    """Downloads with aiohttp, keeping the connections open between requests.

    aiohttp takes the proxy with the request, so one kind of session serves
    every proxy; the cookies live in the session, so the sessions are lent one
    at a time: the cookies of a request, and those set on the way when aiohttp
    follows its redirects, stay in the jar of the session until the request is
    over. Then the jar is emptied and the session waits for the next request.
    With ``TLS_CIPHERS`` on there is a kind of session per cipher suite and a
    request picks one at random. ``DOWNLOAD_KEEP_ALIVE = False`` gives every
    request a session of its own, closed with the request. The sessions are
    created on the first request that needs them, inside the running loop.
    """

    logger: Any
    di: Any

    # sessions kept per cipher suite for the requests to come; a busier moment makes more, closed once over
    IDLE_LIMIT = 4
    CIPHER_SESSIONS = 4

    def __init__(self, settings: Settings, crawler: Crawler) -> None:
        self.settings = settings
        self.crawler = crawler
        self.keep_alive = settings.getbool('DOWNLOAD_KEEP_ALIVE')
        self.verify = settings.getbool('DOWNLOAD_TLS_VERIFY')
        self._warned_no_verify = False
        # the sessions waiting for a request, by cipher suite; -1 is the one without a cipher suite
        self._idle: dict[int, list[aiohttp.ClientSession]] = {}

    def _build_timeout(self, timeout_val: Any = None) -> aiohttp.ClientTimeout:
        if isinstance(timeout_val, aiohttp.ClientTimeout):
            return timeout_val
        total = 20 if timeout_val is None else timeout_val
        return aiohttp.ClientTimeout(total=total)

    def _new_session(self, cipher: int) -> aiohttp.ClientSession:
        """A session for cipher suite *cipher* (-1: the default TLS configuration)."""
        # True is aiohttp's own verification; False skips it, for certificates that cannot be verified
        ssl_arg: ssl.SSLContext | bool = True if self.verify else False
        if cipher >= 0:
            context = cipher_context(self.logger)
            if context is not None:
                ssl_arg = context
        return aiohttp.ClientSession(
            timeout=self._build_timeout(self.settings.get('DOWNLOAD_TIMEOUT', 20)),
            # proxies and credentials from the environment, as a session made per request had them
            trust_env=True,
            json_serialize=ujson.dumps,
            # unsafe keeps the cookies of a host given as an IP address, as the other libraries keep them
            cookie_jar=aiohttp.CookieJar(unsafe=True),
            connector=aiohttp.TCPConnector(ssl=ssl_arg, limit=100),
        )

    async def _take(self, cipher: int) -> tuple[aiohttp.ClientSession, bool]:
        """A session for a request, and whether it is kept afterwards."""
        if not self.keep_alive:
            return self._new_session(cipher), False
        sessions = self._idle.setdefault(cipher, [])
        if sessions:
            return sessions.pop(), True
        return self._new_session(cipher), True

    async def _give_back(self, cipher: int, session: aiohttp.ClientSession, keep: bool) -> None:
        """The session of a request that is over: kept for the next ones, or closed."""
        sessions = self._idle.get(cipher) if keep else None
        if sessions is not None and len(sessions) < self.IDLE_LIMIT:
            sessions.append(session)
        else:
            await session.close()

    @classmethod
    def from_settings(cls, settings: Settings, crawler: Crawler) -> AioHttpDownloadHandler:
        return cls(settings, crawler)

    @classmethod
    def from_crawler(cls, crawler: Crawler) -> AioHttpDownloadHandler:
        return cls.from_settings(crawler.settings, crawler)

    async def download_request(self, request: Request, spider: Spider) -> TextResponse:
        if not self.verify and not self._warned_no_verify:
            self._warned_no_verify = True
            self.logger.warning('TLS certificate verification is off (DOWNLOAD_TLS_VERIFY = False)')
        session_kwargs: dict[str, Any] = {
            'timeout': self._build_timeout(self.settings.get('DOWNLOAD_TIMEOUT', 20)),
            'cookies': dict(request.cookies),
            # the redirect middleware turns this off to see the 3xx responses itself
            'allow_redirects': request.meta.get('allow_redirects', True),
            'headers': request_headers(request),
        }
        if request.json is not None:
            session_kwargs['json'] = request.json
        elif request.body:
            session_kwargs['data'] = request.body

        if request.meta.get("proxy"):
            session_kwargs["proxy"] = request.meta['proxy']
            self.logger.debug(f"use {request.meta['proxy']} crawling: {request.url}")

        ciphers = bool(request.meta.get('TLS_CIPHERS') or self.settings.get('TLS_CIPHERS'))
        cipher = cipher_index(ciphers, self.CIPHER_SESSIONS)
        session, keep = await self._take(cipher)

        try:
            async with session.request(request.method, request.url, **session_kwargs) as response:
                content = await response.read()
        except Exception as e:
            raise_download_error(e, request, self.logger)
        finally:
            # the jar of the session was this request's: its cookies, and those its redirects set
            session.cookie_jar.clear()
            await self._give_back(cipher, session, keep)

        return self.di.get("response")(
            str(response.url),
            status=response.status,
            headers=response.headers,
            body=content,
            cookies=response.cookies,
            _response=response)

    async def close(self) -> None:
        idle, self._idle = list(self._idle.values()), {}
        closed = False
        for sessions in idle:
            for session in sessions:
                if not session.closed:
                    await session.close()
                    closed = True
        if closed:
            # Wait 250 ms for the underlying SSL connections to close
            # https://docs.aiohttp.io/en/latest/client_advanced.html#graceful-shutdown
            await asyncio.sleep(0.250)

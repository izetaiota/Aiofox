from __future__ import annotations

import asyncio
import ssl
from collections import OrderedDict
import aiohttp

from typing import TYPE_CHECKING, Any
from urllib.parse import urlsplit, urlunsplit

from aiofox.core.downloader.handlers._errors import raise_download_error
from aiofox.core.downloader.handlers._utils import cipher_context, cipher_index, redact_proxy, request_headers
from aiofox.exceptions import NotConfigured
from aiofox.utils.tools import dumps_compact

if TYPE_CHECKING:
    from aiofox.crawler import Crawler
    from aiofox.http import Request, TextResponse
    from aiofox.settings import Settings
    from aiofox.spider import Spider


class AioHttpDownloadHandler:
    """Downloads with aiohttp, keeping the connections open between requests.

    aiohttp takes an HTTP proxy with the request, so one kind of session
    serves every request, whatever its proxy; a SOCKS proxy is a property of
    the connector, so the sessions going through one are kept apart. The
    cookies live in the session, so the sessions are lent one at a time: the
    cookies of a request, and those set on the way when aiohttp follows its
    redirects, stay in the jar of the session until the request is over.
    Then the jar is emptied and the session waits for the next request.
    With ``TLS_CIPHERS`` on there is a kind of session per cipher suite and a
    request picks one at random. ``DOWNLOAD_KEEP_ALIVE = False`` gives every
    request a session of its own, closed with the request. The sessions are
    created on the first request that needs them, inside the running loop.

    A ``socks5://`` or ``socks5h://`` proxy needs the ``aiohttp-socks``
    package (``pip install "aiofox[socks]"``); without it the request fails
    with a ``NotConfigured`` that says so.
    """

    logger: Any
    di: Any

    SOCKS_SCHEMES = ('socks4', 'socks4a', 'socks5', 'socks5h')
    # kinds of sessions kept at most (each SOCKS proxy gets its own connector)
    CLIENT_LIMIT = 64
    # sessions kept per kind for the requests to come; a busier moment makes more, closed once over
    IDLE_LIMIT = 4
    CIPHER_SESSIONS = 4

    def __init__(self, settings: Settings, crawler: Crawler) -> None:
        self.settings = settings
        self.crawler = crawler
        self.keep_alive = settings.getbool('DOWNLOAD_KEEP_ALIVE')
        self.verify = settings.getbool('DOWNLOAD_TLS_VERIFY')
        self._warned_no_verify = False
        # the sessions waiting for a request, by (cipher suite, SOCKS proxy): -1 is the suite "none",
        # '' the proxy "none or taken with the request"
        self._idle: OrderedDict[tuple[int, str], list[aiohttp.ClientSession]] = OrderedDict()

    def _build_timeout(self, timeout_val: Any = None) -> aiohttp.ClientTimeout:
        if isinstance(timeout_val, aiohttp.ClientTimeout):
            return timeout_val
        total = 20 if timeout_val is None else timeout_val
        return aiohttp.ClientTimeout(total=total)

    @classmethod
    def _socks_proxy(cls, proxy: Any) -> str:
        """The URL of *proxy* when it speaks SOCKS (aiohttp needs a connector of its own for it), else ``''``."""
        if proxy and urlsplit(str(proxy)).scheme in cls.SOCKS_SCHEMES:
            return str(proxy)
        return ''

    def _new_session(self, key: tuple[int, str]) -> aiohttp.ClientSession:
        """A session of a kind: cipher suite and SOCKS proxy (-1 and ``''``: neither)."""
        # True is aiohttp's own verification; False skips it, for certificates that cannot be verified
        ssl_arg: ssl.SSLContext | bool = True if self.verify else False
        cipher, socks = key
        if cipher >= 0:
            context = cipher_context(self.logger, verify=self.verify)
            if context is not None:
                ssl_arg = context
        if socks:
            connector = self._socks_connector(socks, ssl_arg)
        else:
            connector = aiohttp.TCPConnector(ssl=ssl_arg, limit=100)
        return aiohttp.ClientSession(
            timeout=self._build_timeout(self.settings.get('DOWNLOAD_TIMEOUT', 20)),
            # proxies and credentials from the environment, as a session made per request had them
            trust_env=True,
            # the body of a JSON request is written the way a crawl writes its JSON: compact
            json_serialize=dumps_compact,
            # unsafe keeps the cookies of a host given as an IP address, as the other libraries keep them
            cookie_jar=aiohttp.CookieJar(unsafe=True),
            connector=connector,
        )

    @staticmethod
    def _socks_connector(proxy: str, ssl_arg: ssl.SSLContext | bool) -> Any:
        try:
            from aiohttp_socks import ProxyConnector
        except ImportError as exc:
            raise NotConfigured(
                f'A SOCKS proxy needs the aiohttp-socks package with the aiohttp handler: '
                f'pip install "aiofox[socks]" (proxy {redact_proxy(proxy)})') from exc
        # aiohttp-socks knows no socks5h: it has the proxy resolve the name when told to
        parts = urlsplit(proxy)
        remote = parts.scheme == 'socks5h'
        if remote:
            proxy = urlunsplit(('socks5', parts.netloc, '', '', ''))
        return ProxyConnector.from_url(proxy, rdns=True if remote else None, ssl=ssl_arg, limit=100)

    async def _take(self, key: tuple[int, str]) -> tuple[aiohttp.ClientSession, bool]:
        """A session of a kind for a request, and whether it is kept afterwards."""
        if not self.keep_alive:
            return self._new_session(key), False
        if key in self._idle:
            self._idle.move_to_end(key)
            sessions = self._idle[key]
            if sessions:
                return sessions.pop(), True
        else:
            if len(self._idle) >= self.CLIENT_LIMIT:
                for session in self._idle.popitem(last=False)[1]:
                    if not session.closed:
                        await session.close()
            self._idle[key] = []
        return self._new_session(key), True

    async def _give_back(self, key: tuple[int, str], session: aiohttp.ClientSession, keep: bool) -> None:
        """The session of a request that is over: kept for the next ones, or closed."""
        sessions = self._idle.get(key) if keep else None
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

        proxy = request.meta.get('proxy')
        # a SOCKS proxy goes with the session, in its connector; an HTTP one with the request
        socks = self._socks_proxy(proxy)
        if proxy:
            if not socks:
                session_kwargs['proxy'] = proxy
            self.logger.debug(f"use {redact_proxy(proxy)} crawling: {request.url}")

        ciphers = bool(request.meta.get('TLS_CIPHERS') or self.settings.get('TLS_CIPHERS'))
        key = (cipher_index(ciphers, self.CIPHER_SESSIONS), socks)
        session, keep = await self._take(key)

        try:
            async with session.request(request.method, request.url, **session_kwargs) as response:
                content = await response.read()
        except Exception as e:
            raise_download_error(e, request, self.logger)
        finally:
            # the jar of the session was this request's: its cookies, and those its redirects set
            session.cookie_jar.clear()
            await self._give_back(key, session, keep)

        return self.di.get("response")(
            str(response.url),
            status=response.status,
            headers=response.headers,
            body=content,
            cookies=response.cookies,
            _response=response)

    async def close(self) -> None:
        idle, self._idle = list(self._idle.values()), OrderedDict()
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

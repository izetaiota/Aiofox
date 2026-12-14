from __future__ import annotations

from collections import OrderedDict
from typing import TYPE_CHECKING, Any

import httpx

from aiofox.core.downloader.handlers._errors import raise_download_error
from aiofox.core.downloader.handlers._utils import cipher_context, cipher_index, redact_proxy, request_headers

if TYPE_CHECKING:
    from aiofox.crawler import Crawler
    from aiofox.http import Request, TextResponse
    from aiofox.settings import Settings
    from aiofox.spider import Spider


class HttpxDownloadHandler:
    """Downloads with httpx, keeping the connections open between requests.

    httpx takes the proxy when a client is created, not with the request, and
    keeps the cookies in the client. So the clients are kept per proxy and
    cipher suite, and lent one at a time: the cookies of a request, and those
    set on the way when httpx follows its redirects, stay in the jar of the
    client until the request is over. Then the jar is emptied and the client
    waits for the next request. With ``TLS_CIPHERS`` on a request picks one of
    ``CIPHER_CLIENTS`` cipher suites at random. ``DOWNLOAD_KEEP_ALIVE = False``
    gives every request a client of its own, closed with the request.
    """

    logger: Any
    di: Any

    # proxies (per cipher suite) whose clients are kept; beyond it, the one that has waited longest gives up its clients
    CLIENT_LIMIT = 64
    # clients kept per proxy and cipher suite for the requests to come; a busier moment makes more, closed once over
    IDLE_LIMIT = 4
    CIPHER_CLIENTS = 4

    def __init__(self, settings: Settings, crawler: Crawler) -> None:
        self.settings = settings
        self.crawler = crawler
        self.keep_alive = settings.getbool('DOWNLOAD_KEEP_ALIVE')
        self.verify = settings.getbool('DOWNLOAD_TLS_VERIFY')
        self._warned_no_verify = False
        # the clients waiting for a request, by (proxy, cipher suite), the least recently used first
        self._idle: OrderedDict[tuple[str, int], list[httpx.AsyncClient]] = OrderedDict()

    @classmethod
    def from_settings(cls, settings: Settings, crawler: Crawler) -> HttpxDownloadHandler:
        return cls(settings, crawler)

    @classmethod
    def from_crawler(cls, crawler: Crawler) -> HttpxDownloadHandler:
        return cls.from_settings(crawler.settings, crawler)

    async def download_request(self, request: Request, spider: Spider) -> TextResponse:
        if not self.verify and not self._warned_no_verify:
            self._warned_no_verify = True
            self.logger.warning('TLS certificate verification is off (DOWNLOAD_TLS_VERIFY = False)')
        proxy = request.meta.get("proxy")
        ciphers = bool(request.meta.get('TLS_CIPHERS') or self.settings.get('TLS_CIPHERS'))
        key = (self._proxy_key(proxy), cipher_index(ciphers, self.CIPHER_CLIENTS))
        client, keep = await self._take(key, proxy)
        request_kwargs: dict[str, Any] = {
            'timeout': self.settings.get('DOWNLOAD_TIMEOUT'),
            'headers': request_headers(request),
            # the redirect middleware turns this off to see the 3xx responses itself
            'follow_redirects': request.meta.get('allow_redirects', True),
        }
        if request.json is not None:
            request_kwargs['json'] = request.json
        elif request.body:
            if isinstance(request.body, dict):
                request_kwargs['data'] = request.body
            else:
                request_kwargs['content'] = request.body
        if proxy:
            self.logger.debug(f"use {redact_proxy(proxy)} crawling: {request.url}")

        try:
            # the jar of the client is this request's for now: its cookies go in, and those its redirects set
            client.cookies.update(dict(request.cookies))
            response = await client.request(request.method, request.url, **request_kwargs)
            content = await response.aread()
        except Exception as e:
            raise_download_error(e, request, self.logger)
        finally:
            client.cookies.clear()
            await self._give_back(key, client, keep)

        return self.di.get("response")(
            str(response.url),
            status=response.status_code,
            headers=response.headers,
            body=content,
            cookies=response.cookies,
            _response=response)

    async def _take(self, key: tuple[str, int], proxy: Any) -> tuple[httpx.AsyncClient, bool]:
        """A client for a request, and whether it is kept afterwards."""
        if not self.keep_alive:
            return self._new_client(proxy, key[1]), False
        if key in self._idle:
            self._idle.move_to_end(key)
            clients = self._idle[key]
            if clients:
                return clients.pop(), True
        else:
            if len(self._idle) >= self.CLIENT_LIMIT:
                # the proxy that has waited longest gives up its clients
                for client in self._idle.popitem(last=False)[1]:
                    await client.aclose()
            self._idle[key] = []
        return self._new_client(proxy, key[1]), True

    async def _give_back(self, key: tuple[str, int], client: httpx.AsyncClient, keep: bool) -> None:
        """The client of a request that is over: kept for the next ones, or closed."""
        # None when the key gave up its clients while the request was on
        clients = self._idle.get(key) if keep else None
        if clients is not None and len(clients) < self.IDLE_LIMIT:
            clients.append(client)
        else:
            await client.aclose()

    @staticmethod
    def _proxy_key(proxy: Any) -> str:
        if isinstance(proxy, dict):
            return str(sorted((scheme, str(url)) for scheme, url in proxy.items()))
        return str(proxy or '')

    def _new_client(self, proxy: Any, cipher: int) -> httpx.AsyncClient:
        """A new client: what does not change from request to request goes here."""
        client_kwargs: dict[str, Any] = {'verify': self.verify}
        if cipher >= 0:
            context = cipher_context(self.logger, verify=self.verify)
            if context is not None:
                client_kwargs['verify'] = context
        if isinstance(proxy, dict):
            # a proxy per URL scheme: one transport each
            client_kwargs['mounts'] = {
                scheme: httpx.AsyncHTTPTransport(proxy=url, verify=client_kwargs['verify'])
                if isinstance(url, str) else url
                for scheme, url in proxy.items()
            }
        elif proxy:
            client_kwargs['proxy'] = proxy
        return httpx.AsyncClient(**client_kwargs)

    async def close(self) -> None:
        idle, self._idle = self._idle, OrderedDict()
        for clients in idle.values():
            for client in clients:
                await client.aclose()

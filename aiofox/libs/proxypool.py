"""A pool of proxy servers (setting ``PROXY_POOL_ENABLED``).

The pool hands out proxies, remembers how each of them has been doing, and
stops handing out the ones that keep failing. ``ProxyPoolMiddleware`` does the
handing out for a crawl; the pool may be used on its own as well.
"""
from __future__ import annotations

import json
import random
import time

from pathlib import Path
from typing import TYPE_CHECKING, Any, Iterable

from urllib.parse import urlsplit

if TYPE_CHECKING:
    from collections.abc import Iterator

    from aiofox.settings import Settings

SCHEMES = ('http', 'https', 'socks5', 'socks5h')


def normalize(url: str, scheme: str = 'http') -> str:
    """The full URL of a proxy, written as ``host:port``, ``user:pass@host:port``
    or already with its scheme. Without one, *scheme* is assumed."""
    url = url.strip()
    if '://' not in url:
        url = f'{scheme}://{url}'
    parts = urlsplit(url)
    if parts.scheme not in SCHEMES:
        raise ValueError(f'Unsupported proxy scheme in {url!r}: {parts.scheme!r} is not one of {", ".join(SCHEMES)}')
    if not parts.hostname:
        raise ValueError(f'Proxy without a host: {url!r}')
    try:
        parts.port
    except ValueError as exc:
        raise ValueError(f'Proxy with an invalid port: {url!r} ({exc})') from None
    return url.rstrip('/')


def parse_proxy_list(text: str) -> list[str]:
    """The proxies in the answer of ``PROXY_LIST_URL``: a JSON array (or an
    object holding one), or one proxy per line."""
    text = text.strip()
    if text.startswith(('[', '{')):
        data: Any = json.loads(text)
        if isinstance(data, dict):
            # the first list in the object
            data = next((value for value in data.values() if isinstance(value, list)), None)
        if not isinstance(data, list):
            raise ValueError('The proxy list is neither an array nor an object holding one')
        return [str(item) for item in data]
    return [line.strip() for line in text.splitlines() if line.strip() and not line.strip().startswith('#')]


def read_proxy_file(path: str) -> list[str]:
    """The proxies in a file, one per line; blank lines and ``#`` comments are skipped."""
    return parse_proxy_list(Path(path).read_text(encoding='utf-8'))


class Proxy:
    """One proxy server, and how it has been doing."""

    def __init__(self, url: str, scheme: str = 'http') -> None:
        self.url = normalize(url, scheme)
        parts = urlsplit(self.url)
        self.scheme = parts.scheme
        self.port = parts.port
        # what the logs and the stats show: never the credentials
        self.label = f'{parts.hostname}:{self.port}' if self.port else (parts.hostname or '')
        # failures in a row
        self.failures = 0
        # monotonic time before which the pool does not hand the proxy out
        self.disabled_until = 0.0
        # seconds, of the last request that went through it
        self.latency: float | None = None
        # health checks failed in a row
        self.check_failures = 0
        # put out of the pool for good by the health check
        self.dead = False

    def available(self, now: float | None = None) -> bool:
        """Whether the pool may hand the proxy out now."""
        return not self.dead and self.disabled_until <= (time.monotonic() if now is None else now)

    def mark_success(self, latency: float | None = None) -> None:
        self.failures = 0
        self.disabled_until = 0.0
        if latency is not None:
            self.latency = latency

    def mark_failure(self, max_failures: int = 3, ban_time: float = 300.0,
                     now: float | None = None) -> bool:
        """Count a failure. Returns whether it put the proxy out of the pool for *ban_time*."""
        self.failures += 1
        if self.failures >= max(1, max_failures):
            self.disable(ban_time, now)
            return True
        return False

    def disable(self, ban_time: float, now: float | None = None) -> None:
        """Keep the proxy out of the pool for *ban_time* seconds."""
        self.failures = 0
        self.disabled_until = (time.monotonic() if now is None else now) + ban_time

    def __repr__(self) -> str:
        return f'<Proxy {self.label}{" dead" if self.dead else ""}>'


class ProxyPool:
    """The proxies of a crawl, and which one to use next.

    ``strategy`` picks among the proxies that can be used:

    - ``round_robin``: one after the other, in the order they came in;
    - ``random``: any, with equal chance;
    - ``fastest``: the one whose last request was the shortest (a proxy that
      has not been used yet comes last).

    A proxy that failed ``max_failures`` times in a row is left out for
    ``ban_time`` seconds, then tried again.
    """

    def __init__(self, proxies: Iterable[str] = (), strategy: str = 'round_robin', scheme: str = 'http',
                 max_failures: int = 3, ban_time: float = 300.0, rand: random.Random | None = None) -> None:
        if strategy not in ('round_robin', 'random', 'fastest'):
            raise ValueError(f'Unknown proxy strategy {strategy!r}: round_robin, random or fastest')
        self.strategy = strategy
        self.scheme = scheme
        self.max_failures = max(1, int(max_failures))
        self.ban_time = float(ban_time)
        # by URL, in the order they came in
        self._proxies: dict[str, Proxy] = {}
        self._turn = 0
        self._random = rand or random.Random()
        self.add_all(proxies)

    @classmethod
    def from_settings(cls, settings: Settings) -> ProxyPool:
        """The pool as ``PROXY_LIST`` and ``PROXY_LIST_FILE`` fill it (``PROXY_LIST_URL``
        is fetched by the middleware, which has the event loop for it)."""
        pool = cls(
            proxies=settings.getlist('PROXY_LIST'),
            strategy=settings.get('PROXY_STRATEGY'),
            scheme=settings.get('PROXY_SCHEME'),
            max_failures=settings.getint('PROXY_MAX_FAILURES'),
            ban_time=settings.getfloat('PROXY_BAN_TIME'),
        )
        path = settings.get('PROXY_LIST_FILE')
        if path:
            pool.add_all(read_proxy_file(path))
        return pool

    def __len__(self) -> int:
        return len(self._proxies)

    def __iter__(self) -> Iterator[Proxy]:
        return iter(list(self._proxies.values()))

    def __contains__(self, url: object) -> bool:
        return url in self._proxies

    def get(self, url: str | None) -> Proxy | None:
        return self._proxies.get(url or '')

    def all(self) -> list[Proxy]:
        """Every proxy, dead or not."""
        return list(self._proxies.values())

    def available(self) -> list[Proxy]:
        """The proxies that can be used now."""
        return [proxy for proxy in self._proxies.values() if proxy.available()]

    def counts(self) -> dict[str, int]:
        """How many proxies there are, and how many of each kind."""
        available = self.available()
        return {
            'total': len(self._proxies),
            'available': len(available),
            'banned': sum(1 for proxy in self._proxies.values() if not proxy.dead) - len(available),
            'dead': sum(1 for proxy in self._proxies.values() if proxy.dead),
        }

    def add_all(self, urls: Iterable[str]) -> list[Proxy]:
        """Add the proxies not in the pool yet; returns the ones added."""
        added = []
        for url in urls:
            if not url or not url.strip():
                continue
            proxy = Proxy(url, self.scheme)
            if proxy.url in self._proxies:
                continue
            self._proxies[proxy.url] = proxy
            added.append(proxy)
        return added

    def replace_all(self, urls: Iterable[str]) -> tuple[list[Proxy], list[Proxy]]:
        """Make the pool hold *urls* and nothing else. The proxies that stay keep their record.
        Returns (added, removed)."""
        items = [u for u in urls if u and u.strip()]
        keep = {normalize(url, self.scheme) for url in items}
        removed = [proxy for url, proxy in list(self._proxies.items()) if url not in keep]
        for proxy in removed:
            del self._proxies[proxy.url]
        return self.add_all(items), removed

    def take(self, exclude: Iterable[str] = ()) -> Proxy | None:
        """The proxy for the next request, or ``None`` when there is none to use:
        every one is dead, banned for now, or in *exclude* (their URLs)."""
        left = set(exclude)
        ready = [proxy for proxy in self._proxies.values() if proxy.url not in left and proxy.available()]
        if not ready:
            return None
        if self.strategy == 'random':
            return self._random.choice(ready)
        if self.strategy == 'fastest':
            return min(ready, key=lambda proxy: (proxy.latency is None, proxy.latency or 0.0))
        # round robin over every proxy, ready or not: one left out does not stop the turn
        order = list(self._proxies.values())
        for _ in order:
            proxy = order[self._turn % len(order)]
            self._turn += 1
            if proxy in ready:
                return proxy
        return None

    def report_success(self, proxy: Proxy, latency: float | None = None) -> None:
        proxy.mark_success(latency)

    def report_failure(self, proxy: Proxy, now: float | None = None) -> bool:
        """A request failed through *proxy*. Returns whether that put it out of the pool."""
        return proxy.mark_failure(self.max_failures, self.ban_time, now)

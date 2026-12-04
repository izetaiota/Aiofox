"""What is cached, and when a cached response is used."""
from __future__ import annotations

import time
from urllib.parse import urlparse
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from aiofox.http import Request, Response
    from aiofox.settings import Settings


class CachePolicy:
    """Decide what is cached and for how long a cached response is used.

    This is the cache hook of Aiofox: ``HTTPCACHE_POLICY`` may name any class
    that takes the settings in its constructor and implements the methods
    below, to cache by other rules (headers, URL patterns, ...).
    """

    def __init__(self, settings: Settings) -> None:
        self.settings = settings

    def should_cache_request(self, request: Request) -> bool:
        """Whether the response to *request* may be stored."""
        raise NotImplementedError

    def should_cache_response(self, response: Response, request: Request) -> bool:
        """Whether *response*, just received for *request*, is stored."""
        raise NotImplementedError

    def should_use_cached_response(self, response: Response, request: Request) -> bool:
        """Whether the cached *response* may answer *request* (when it is fresh)."""
        return True

    def is_cached_response_fresh(self, response: Response, request: Request) -> bool:
        """Whether the cached *response* is still worth answering with. A stale
        one is not used: the page is downloaded and stored again."""
        raise NotImplementedError


class DummyPolicy(CachePolicy):
    """The default policy: cache GET responses, use them until they are
    ``HTTPCACHE_EXPIRATION_SECS`` seconds old (never expire when it is 0).

    A request is not cached when its ``meta["dont_cache"]`` is true, and a
    response is not when it has the ``dont_cache`` flag.
    """

    def __init__(self, settings: Settings) -> None:
        super().__init__(settings)
        self.ignore_schemes = settings.getlist('HTTPCACHE_IGNORE_SCHEMES')
        self.ignore_http_codes = {int(code) for code in settings.getlist('HTTPCACHE_IGNORE_HTTP_CODES')}
        self.expiration_secs = settings.getint('HTTPCACHE_EXPIRATION_SECS')

    def should_cache_request(self, request: Request) -> bool:
        if request.meta.get('dont_cache', False):
            return False
        return request.method == 'GET' and urlparse(request.url).scheme not in self.ignore_schemes

    def should_cache_response(self, response: Response, request: Request) -> bool:
        return ('dont_cache' not in response.flags
                and response.status not in self.ignore_http_codes)

    def is_cached_response_fresh(self, response: Response, request: Request) -> bool:
        if self.expiration_secs <= 0:
            return True
        # a storage that leaves no time on the response cannot be told stale
        return response.cached_at is None or time.time() - response.cached_at < self.expiration_secs

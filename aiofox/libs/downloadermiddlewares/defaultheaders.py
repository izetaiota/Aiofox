"""Default request headers (setting ``DEFAULT_HEADERS``)."""
from __future__ import annotations

from typing import TYPE_CHECKING, Any, Self

from aiofox.exceptions import NotConfigured
from aiofox.libs.downloadermiddlewares._utils import headers_of, resolve_value
from aiofox.utils.headers import has_header, set_header
from aiofox.utils.log import logger as _module_logger

if TYPE_CHECKING:
    from aiofox.crawler import Crawler
    from aiofox.http import Request


class DefaultHeadersMiddleware:
    """Add the headers of ``DEFAULT_HEADERS`` to the requests that lack them.

    A header already present in a request is never replaced. A value may be a
    list, in which case one item is picked per download slot and kept for the
    whole crawl (header rotation the way ``USER_AGENT`` rotates a user agent),
    or a callable ``f(request, spider)`` returning the value.
    """

    def __init__(self, headers: Any = None) -> None:
        if not headers:
            raise NotConfigured
        self.headers = dict(headers)
        self.logger = getattr(self, 'logger', None) or _module_logger
        # download slot -> the values picked for its rotating headers
        self._picked: dict[str, Any] = {}

    @classmethod
    def from_crawler(cls, crawler: Crawler) -> Self:
        return cls(crawler.settings.getdict('DEFAULT_HEADERS'))

    async def process_request(self, request: Request, spider: Any) -> None:
        headers = headers_of(request)
        for name, spec in self.headers.items():
            if has_header(headers, name):
                continue
            set_header(headers, name, await resolve_value(spec, request, spider, self._picked))

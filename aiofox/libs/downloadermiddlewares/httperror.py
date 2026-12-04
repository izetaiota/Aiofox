"""Filter out responses with error status codes (setting ``HTTPERROR_ENABLED``)."""
from __future__ import annotations

from typing import TYPE_CHECKING, Any, Self

from aiofox.exceptions import HttpError, NotConfigured

if TYPE_CHECKING:
    from aiofox.crawler import Crawler
    from aiofox.http import Request, Response


class HttpErrorMiddleware:
    """Drop the responses whose status code says they are not what was asked for.

    Successful responses (2xx) always go through. Another status goes through
    only when it is allowed: by ``HTTPERROR_ALLOWED_CODES``, by the spider
    (``handle_httpstatus_list``, ``handle_httpstatus_all``) or by the request
    (``meta["handle_httpstatus_list"]``, ``meta["handle_httpstatus_all"]``).
    The others raise :class:`~aiofox.exceptions.HttpError`: the callback is not
    run, and an errback, when there is one, receives the error (its
    ``response`` attribute is the response).
    """

    def __init__(self, allowed_codes: Any = (), stats: Any = None) -> None:
        self.allowed_codes = {int(code) for code in allowed_codes}
        self.stats = stats

    @classmethod
    def from_crawler(cls, crawler: Crawler) -> Self:
        if not crawler.settings.getbool('HTTPERROR_ENABLED'):
            raise NotConfigured
        return cls(
            allowed_codes=crawler.settings.getlist('HTTPERROR_ALLOWED_CODES'),
            stats=getattr(crawler, 'stats', None),
        )

    async def process_response(self, request: Request, response: Response, spider: Any) -> Response:
        if 200 <= response.status < 300:
            return response
        allowed = set(self.allowed_codes)
        allowed.update(getattr(spider, 'handle_httpstatus_list', None) or ())
        allowed.update(request.meta.get('handle_httpstatus_list', None) or ())
        allowed_everything = (getattr(spider, 'handle_httpstatus_all', False)
                              or request.meta.get('handle_httpstatus_all', False))
        if allowed_everything or response.status in allowed:
            return response
        if self.stats:
            self.stats.inc_value(f'httperror/ignore/{response.status}')
        raise HttpError(response, f"Ignoring response with status {response.status}: {response}")

"""Redirect handling in the engine (setting ``REDIRECT_ENABLED``).

The HTTP libraries follow redirects on their own, which hides the intermediate
responses and their ``Set-Cookie`` headers from the other middlewares. With
this middleware enabled, a redirect response is turned into a new request that
goes through the whole downloader again.
"""
from __future__ import annotations

from urllib.parse import urljoin, urlparse
from typing import TYPE_CHECKING, Any, Self

from w3lib.url import safe_url_string

from aiofox.exceptions import NotConfigured
from aiofox.libs.downloadermiddlewares._utils import headers_of
from aiofox.utils.headers import delete_header, get_header
from aiofox.utils.log import logger as _module_logger

if TYPE_CHECKING:
    from aiofox.crawler import Crawler
    from aiofox.http import Request, Response

REDIRECT_STATUSES = (301, 302, 303, 307, 308)
# statuses after which a request that is not a GET becomes one (RFC 9110, 15.4)
_METHOD_CHANGED_BY = (301, 302, 303)
# headers that describe a body: meaningless once the redirected request is a GET
_BODY_HEADERS = ('Content-Type', 'Content-Length', 'Transfer-Encoding')
# headers that must not follow a redirect to another site
_CREDENTIAL_HEADERS = ('Cookie', 'Authorization', 'Proxy-Authorization')


def _origin_key(parsed: Any) -> tuple[str, str | None, int | None]:
    port = parsed.port
    if port is None:
        port = 443 if parsed.scheme == 'https' else (80 if parsed.scheme == 'http' else None)
    return (parsed.scheme, parsed.hostname, port)


class RedirectMiddleware:
    """Follow redirects in the engine, up to ``REDIRECT_MAX_TIMES`` times.

    Per request, ``meta["dont_redirect"] = True`` leaves the response alone
    (the HTTP library then follows the redirect itself). A redirected request
    lists the URLs it went through in ``meta["redirect_urls"]`` and its rank in
    ``meta["redirect_times"]``. Browser requests are not handled: the browser
    follows their redirects itself.
    """

    def __init__(self, max_times: int = 20, statuses: Any = REDIRECT_STATUSES, stats: Any = None) -> None:
        self.max_times = int(max_times)
        self.statuses = {int(status) for status in statuses}
        self.stats = stats
        self.logger = getattr(self, 'logger', None) or _module_logger

    @classmethod
    def from_crawler(cls, crawler: Crawler) -> Self:
        if not crawler.settings.getbool('REDIRECT_ENABLED'):
            raise NotConfigured
        return cls(
            max_times=crawler.settings.getint('REDIRECT_MAX_TIMES'),
            statuses=crawler.settings.getlist('REDIRECT_STATUSES'),
            stats=getattr(crawler, 'stats', None),
        )

    async def process_request(self, request: Request, spider: Any) -> None:
        if request.meta.get('dont_redirect', False) or request.meta.get('playwright', False):
            return
        # let the engine see the redirect response instead of the library silently following it
        request.meta['allow_redirects'] = False

    async def process_response(self, request: Request, response: Response, spider: Any) -> Response | Request:
        if request.meta.get('dont_redirect', False):
            return response
        if response.status not in self.statuses:
            return response
        location = get_header(response.headers, 'Location')
        if not location:
            return response
        self._count(f'redirect/status_code_count/{response.status}')
        times = request.meta.get('redirect_times', 0) + 1
        if times > self.max_times:
            self._count('redirect/max_reached')
            self.logger.warning(
                "Gave up following redirects for {request}: more than REDIRECT_MAX_TIMES ({max_times})",
                **{'request': request, 'max_times': self.max_times},
                extra={'spider': spider})
            return response
        redirected = self._redirected_request(request, response, location, spider)
        if redirected is None:
            return response
        self._count('redirect/count')
        self.logger.debug("Redirecting ({status}) to {url} from {request}",
                          **{'status': response.status, 'url': redirected.url, 'request': request},
                          extra={'spider': spider})
        return redirected

    def _redirected_request(self, request: Request, response: Response, location: str, spider: Any) -> Request | None:
        """The request that follows the redirect, or ``None`` when it must not be followed."""
        url = safe_url_string(urljoin(request.url, location.strip()))
        if urlparse(url).scheme not in ('http', 'https'):
            self._count('redirect/unsupported_scheme')
            self.logger.warning("Not redirecting {request} to a non-HTTP URL: {url}",
                                **{'request': request, 'url': url},
                                extra={'spider': spider})
            return None

        becomes_get = response.status in _METHOD_CHANGED_BY and request.method != 'GET'
        redirected = request.replace(
            url=url,
            method='GET' if becomes_get else request.method,
            body=None if becomes_get else request.body,
            json=None if becomes_get else request.json,
            # a copy: the headers removed below belong to this request only
            headers=headers_of(request).copy(),
        )
        dropped: tuple[str, ...] = _BODY_HEADERS if becomes_get else ()
        if _origin_key(urlparse(request.url)) != _origin_key(urlparse(url)):
            dropped += _CREDENTIAL_HEADERS
        for name in dropped:
            delete_header(redirected.headers, name)

        redirected.meta['redirect_times'] = request.meta.get('redirect_times', 0) + 1
        redirected.meta['redirect_urls'] = list(request.meta.get('redirect_urls', ())) + [request.url]
        redirected.flags.extend(['redirected', f'redirected_{response.status}'])
        return redirected

    def _count(self, key: str) -> None:
        if self.stats:
            self.stats.inc_value(key)

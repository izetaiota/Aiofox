"""Cookie handling (setting ``COOKIES_ENABLED``).

The sites' cookies are kept in a ``http.cookiejar.CookieJar`` and sent back
with the requests of the same crawl. Each ``meta["cookiejar"]`` name gets a
jar of its own, which is how a spider keeps several sessions apart.
"""
from __future__ import annotations

import http.client
import re
import urllib.request
from http.cookiejar import Cookie, CookieJar, DefaultCookiePolicy
from typing import TYPE_CHECKING, Any, Self, cast

from aiofox.exceptions import NotConfigured
from aiofox.libs.downloadermiddlewares._utils import headers_of
from aiofox.utils.headers import get_all, get_header, has_header, set_header
from aiofox.utils.log import logger as _module_logger
from aiofox.utils.othtypes import urlparse_cached

if TYPE_CHECKING:
    from aiofox.crawler import Crawler
    from aiofox.http import Request, Response

# the comma that separates two cookies in a "Set-Cookie" header value the
# HTTP library joined into one string ("sid=1; Path=/, theme=dark; Path=/")
_NEXT_COOKIE = re.compile(r',(?=\s*[^\s=;,"]+=[^;,]*)')


class _RequestAdapter:
    """What ``http.cookiejar`` needs to know about a request.

    ``ignore_cookie_header``: the jar adds nothing to a request that already
    has a ``Cookie`` header. The middleware merges that header with the jar's
    cookies itself, so the jar must not see it.
    """

    def __init__(self, request: Any, ignore_cookie_header: bool = False) -> None:
        self.request = request
        self.ignore_cookie_header = ignore_cookie_header
        self.added_headers: list[tuple[str, str]] = []  # (name, value) pairs the jar wants sent
        parsed = urlparse_cached(request)
        self._host = parsed.hostname or ''
        self._scheme = parsed.scheme

    def get_full_url(self) -> str:
        return self.request.url

    def get_host(self) -> str:
        return self._host

    def get_origin_req_host(self) -> str:
        return self._host

    def get_type(self) -> str:
        return self._scheme

    def is_unverifiable(self) -> bool:
        return False

    @property
    def unverifiable(self) -> bool:
        return False

    def has_header(self, name: str) -> bool:
        if self.ignore_cookie_header and name.lower() == 'cookie':
            return False
        return has_header(self.request.headers, name)

    def header_items(self) -> list[tuple[str, str]]:
        return [(str(key), get_header(self.request.headers, key))
                for key in self.request.headers.keys()]

    def add_unredirected_header(self, name: str, value: str) -> None:
        self.added_headers.append((name, value))


class _ResponseAdapter:
    """What ``http.cookiejar`` needs to know about a response."""

    def __init__(self, response: Any) -> None:
        self.response = response

    def info(self) -> _ResponseAdapter:
        return self

    def get_all(self, name: str, default: Any = None) -> list[str]:
        values = get_all(self.response.headers, name)
        if name.lower() == 'set-cookie':
            values = [part for value in values for part in _NEXT_COOKIE.split(value)]
        return values or list(default or [])


def _with_request_cookies(jar: CookieJar, request: Any, policy: DefaultCookiePolicy) -> CookieJar:
    """A copy of *jar* that also holds the cookies given for *request* alone.

    They are subject to the same rules as the stored ones (domain, path,
    expiry), and never reach the jar the next requests are served from.
    """
    # a CookieJar cannot be deep-copied (it owns a lock): copy its cookies
    clone = CookieJar(policy=policy)
    for stored in jar:
        clone.set_cookie(stored)
    host = urlparse_cached(request).hostname or ''
    for name, value in (request.cookies or {}).items():
        clone.set_cookie(Cookie(
            version=0, name=name, value=str(value), port=None, port_specified=False,
            domain=host, domain_specified=False, domain_initial_dot=False,
            path='/', path_specified=True, secure=False, expires=None,
            discard=True, comment=None, comment_url=None, rest={}))
    return clone


def _merge_cookie_headers(written: str, stored: str) -> str:
    """The "Cookie" header that sends *written* (found in the request) and
    *stored* (the value the jar built). A cookie named in both keeps the
    written one."""
    written_names = {part.split('=', 1)[0].strip() for part in written.split(';') if '=' in part}
    kept = [part.strip() for part in stored.split(';')
            if part.strip() and part.split('=', 1)[0].strip() not in written_names]
    return '; '.join([written.strip()] + kept)


class CookiesMiddleware:
    """Send the cookies the sites set, and remember the new ones.

    ``meta["cookiejar"]`` selects the jar a request uses (the default jar when
    not set). ``meta["dont_merge_cookies"] = True`` leaves a request to the
    HTTP library: neither its cookies nor the response's are merged. Browser
    requests are never touched: their context keeps its own cookies.
    """

    def __init__(self, debug: bool = False) -> None:
        self.debug = debug
        self.logger = getattr(self, 'logger', None) or _module_logger
        self.policy = DefaultCookiePolicy()
        self.jars: dict[tuple[Any, Any], CookieJar] = {}  # (spider, cookiejar name) -> CookieJar

    @classmethod
    def from_crawler(cls, crawler: Crawler) -> Self:
        if not crawler.settings.getbool('COOKIES_ENABLED'):
            raise NotConfigured
        return cls(debug=crawler.settings.getbool('COOKIES_DEBUG'))

    def _jar(self, spider: Any, cookiejar: Any = None) -> CookieJar:
        key = (spider, cookiejar)
        jar = self.jars.get(key)
        if jar is None:
            jar = self.jars[key] = CookieJar(policy=self.policy)
        return jar

    async def process_request(self, request: Request, spider: Any) -> None:
        if request.meta.get('dont_merge_cookies', False) or request.meta.get('playwright', False):
            return
        jar = self._jar(spider, request.meta.get('cookiejar'))
        if request.cookies:
            jar = _with_request_cookies(jar, request, self.policy)
        adapter = _RequestAdapter(request, ignore_cookie_header=True)
        # the jar is told these are the urllib types: it only calls what the adapters implement
        jar.add_cookie_header(cast(urllib.request.Request, adapter))
        stored = [value for name, value in adapter.added_headers if name.lower() == 'cookie']
        # the complete "Cookie" header goes in the request itself: left to the
        # HTTP library, request.cookies would replace it instead of completing it
        headers = headers_of(request)
        written = get_header(headers, 'Cookie', '')
        header = _merge_cookie_headers(written, '; '.join(stored)) if written else '; '.join(stored)
        if header:
            set_header(headers, 'Cookie', header)
            if self.debug:
                self.logger.debug("Sending cookies to {request}: {header}",
                                  **{'request': request, 'header': stored or header},
                                  extra={'spider': spider})
        request.cookies = {}

    async def process_response(self, request: Request, response: Response, spider: Any) -> Response:
        if request.meta.get('dont_merge_cookies', False) or request.meta.get('playwright', False):
            return response
        self._jar(spider, request.meta.get('cookiejar')).extract_cookies(
            cast(http.client.HTTPResponse, _ResponseAdapter(response)),
            cast(urllib.request.Request, _RequestAdapter(request)))
        if self.debug:
            self.logger.debug("Cookies set by {response}: {cookies}",
                              **{'response': response,
                                 'cookies': get_all(response.headers, 'Set-Cookie')},
                              extra={'spider': spider})
        return response

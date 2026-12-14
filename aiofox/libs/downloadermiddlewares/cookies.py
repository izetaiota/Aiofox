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

from aiofox import signals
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


class _Hop:
    """A response a redirect went through, as the adapters above read it."""

    __slots__ = ('url', 'headers', '__weakref__')

    def __init__(self, url: str, headers: Any) -> None:
        self.url = url
        self.headers = headers


def _hops(response: Any) -> list[_Hop]:
    """The responses a redirect went through when the HTTP library followed it itself.

    Their ``Set-Cookie`` headers (the session a login that is answered with a
    redirect sets, above all) would stay unseen otherwise: the library hands
    over the response at the end of the redirect alone. Each is read with its
    own address, so that a cookie set on another host on the way stays there.
    """
    history = getattr(getattr(response, '_response', None), 'history', None) or []
    return [_Hop(str(hop.url), hop.headers) for hop in history]


def _merge_cookie_headers(written: str, stored: str) -> str:
    """The "Cookie" header that sends *written* (found in the request) and
    *stored* (the value the jar built). A cookie named in both keeps the
    written one."""
    written_names = {part.split('=', 1)[0].strip() for part in written.split(';') if '=' in part}
    kept = [part.strip() for part in stored.split(';')
            if part.strip() and part.split('=', 1)[0].strip() not in written_names]
    return '; '.join([written.strip()] + kept)


# where process_request keeps what it found and what it wrote, for the requests
# built later out of that one (a redirect, a retry): see _written_by_hand
_WRITTEN = '_cookie_header_written'
_HEADER = '_cookie_header'


def _written_by_hand(request: Any, headers: Any) -> str:
    """The part of the "Cookie" header of *request* that was written by hand.

    A redirect or a retry builds its request out of the one that went before,
    the header this middleware wrote on it included: that header is a moment
    old, and the cookies the site set since (the session of a login that was
    answered with a redirect, above all) must win over it. So a header that is
    still the one this middleware wrote counts as written by hand only in the
    part that was written by hand then; anything else was changed on the way
    and is taken as it comes.
    """
    header = get_header(headers, 'Cookie', '')
    if header and header == request.meta.get(_HEADER):
        return request.meta.get(_WRITTEN, '')
    return header


class CookiesMiddleware:
    """Send the cookies the sites set, and remember the new ones.

    ``meta["cookiejar"]`` selects the jar a request uses (the default jar when
    not set). ``meta["dont_merge_cookies"] = True`` leaves a request to the
    HTTP library: neither its cookies nor the response's are merged. Browser
    requests are never touched: their context keeps its own cookies.

    When the HTTP library follows a redirect itself (``REDIRECT_ENABLED`` is
    off), the cookies set on the way are kept as well, read from each response
    of the redirect.

    A "Cookie" header written by hand on a request is sent as it is, completed
    with the cookies of the jar; what the middleware wrote is kept on the
    request, so that a redirect or a retry, which builds its request out of
    that one, sends the cookies the site set since in place of their earlier
    values.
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
        o = cls(debug=crawler.settings.getbool('COOKIES_DEBUG'))
        crawler.signals.connect(o.spider_closed, signal=signals.spider_closed)
        return o

    def spider_closed(self, spider: Any, reason: str = '') -> None:
        for key in [k for k in self.jars if k[0] == spider]:
            del self.jars[key]

    def _jar(self, spider: Any, cookiejar: Any = None) -> CookieJar:
        key = (spider, cookiejar)
        jar = self.jars.get(key)
        if jar is None:
            jar = self.jars[key] = CookieJar(policy=self.policy)
        else:
            jar.clear_expired_cookies()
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
        written = _written_by_hand(request, headers)
        header = _merge_cookie_headers(written, '; '.join(stored)) if written else '; '.join(stored)
        request.meta[_WRITTEN] = written
        request.meta[_HEADER] = header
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
        jar = self._jar(spider, request.meta.get('cookiejar'))
        for hop in _hops(response):
            jar.extract_cookies(
                cast(http.client.HTTPResponse, _ResponseAdapter(hop)),
                cast(urllib.request.Request, _RequestAdapter(hop)))
        jar.extract_cookies(
            cast(http.client.HTTPResponse, _ResponseAdapter(response)),
            cast(urllib.request.Request, _RequestAdapter(request)))
        if self.debug:
            self.logger.debug("Cookies set by {response}: {cookies}",
                              **{'response': response,
                                 'cookies': [value for hop in _hops(response)
                                             for value in get_all(hop.headers, 'Set-Cookie')]
                                            + get_all(response.headers, 'Set-Cookie')},
                              extra={'spider': spider})
        return response

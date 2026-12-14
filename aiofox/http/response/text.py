from __future__ import annotations

from collections.abc import Generator, Mapping
from contextlib import suppress
from http.cookies import SimpleCookie
from typing import Any, Callable

import json
import re
import parsel
from w3lib.encoding import (html_body_declared_encoding, html_to_unicode,
                            http_content_type_encoding, resolve_encoding)
from w3lib.html import strip_html5_whitespace
from parsel import Selector

from aiofox.http import Request
from aiofox.http.response import Response
from aiofox.utils.headers import get_header
from aiofox.utils.tools import to_unicode, memoizemethod_noargs, call_helper


class TextResponse(Response):

    _DEFAULT_ENCODING = 'ascii'

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        self._encoding = kwargs.pop('encoding', None)
        self._cached_benc: str | None = None
        self._cached_ubody: str | None = None
        self._cached_selector: Selector | None = None
        self.cookies = self._set_cookies(kwargs.pop("cookies", None))
        super().__init__(*args, **kwargs)

    @staticmethod
    def _set_cookies(cookies_raw: Any) -> dict[str, str]:
        cookies: dict[str, str] = {}
        if cookies_raw is None:
            return cookies
        if isinstance(cookies_raw, Mapping):
            for name, value in cookies_raw.items():
                cookies[str(name)] = str(getattr(value, 'value', value))
            return cookies
        items = cookies_raw if isinstance(cookies_raw, (list, tuple)) else str(cookies_raw).splitlines()
        for entry in items:
            line = entry.decode('utf-8', 'replace') if isinstance(entry, bytes) else str(entry)
            stripped = line.strip()
            if not stripped:
                continue
            if stripped.lower().startswith('set-cookie:'):
                stripped = stripped[len('set-cookie:'):].strip()
            jar: SimpleCookie = SimpleCookie()
            try:
                jar.load(stripped)
            except Exception:
                jar = SimpleCookie()
            if jar:
                for name, morsel in jar.items():
                    cookies[name] = morsel.value
            else:
                match = re.match(r'^([^=;\s]+)=([^;]*)', stripped)
                if match:
                    cookies[match.group(1)] = match.group(2)
        return cookies

    def _set_url(self, url: str) -> None:
        if isinstance(url, str):
            self._url = to_unicode(url, self.encoding)
        else:
            super()._set_url(url)

    def _set_body(self, body: Any) -> None:
        self._body = b''  # used by encoding detection
        if isinstance(body, str):
            if self._encoding is None:
                self._encoding = 'utf-8'
            self._body = body.encode(self._encoding)
        else:
            super()._set_body(body)

    def replace(self, *args: Any, **kwargs: Any) -> Response:
        kwargs.setdefault('encoding', self.encoding)
        return Response.replace(self, *args, **kwargs)

    @property
    def encoding(self) -> str:
        return self._declared_encoding() or self._body_inferred_encoding()

    def _declared_encoding(self) -> str | None:
        return self._encoding or self._headers_encoding() \
            or self._body_declared_encoding()

    def body_as_unicode(self) -> str:
        """Return body as unicode"""
        return self.text

    @property
    def text(self) -> str:
        """ Body as unicode """
        # access self.encoding before _cached_ubody to make sure
        # _body_inferred_encoding is called
        benc = self.encoding
        if self._cached_ubody is None:
            charset = 'charset=%s' % benc
            self._cached_ubody = html_to_unicode(charset, self.body)[1]
        return self._cached_ubody

    @property
    async def json(self) -> Any:
        """The body parsed as JSON.

        The library that downloaded the response parses it when it can (it may
        have the parsed body at hand); responses built by Aiofox itself, such
        as browser renderings and cache hits, are parsed here.
        """
        response = self._response
        parse = getattr(response, 'json', None) if response is not None else None
        if callable(parse):
            return await call_helper(parse)
        return json.loads(self.text)

    @memoizemethod_noargs
    def _headers_encoding(self) -> str | None:
        content_type = get_header(self.headers, 'Content-Type', '')
        return http_content_type_encoding(content_type)

    def _body_inferred_encoding(self) -> str:
        if self._cached_benc is None:
            content_type = get_header(self.headers, 'Content-Type', '')
            benc, ubody = html_to_unicode(content_type, self.body,
                                          auto_detect_fun=self._auto_detect_fun,
                                          default_encoding=self._DEFAULT_ENCODING)
            self._cached_benc = benc
            self._cached_ubody = ubody
        return self._cached_benc

    def _auto_detect_fun(self, text: bytes) -> Any:
        for enc in (self._DEFAULT_ENCODING, 'utf-8', 'cp1252'):
            try:
                text.decode(enc)
            except UnicodeError:
                continue
            return resolve_encoding(enc)

    @memoizemethod_noargs
    def _body_declared_encoding(self) -> str | None:
        return html_body_declared_encoding(self.body)

    @property
    def selector(self) -> Selector:
        if self._cached_selector is None:
            text = self.text
            self._cached_selector = Selector(text)
        return self._cached_selector

    def xpath(self, query: str, **kwargs: Any) -> parsel.SelectorList[Any]:
        return self.selector.xpath(query, **kwargs)

    def css(self, query: str) -> parsel.SelectorList[Any]:
        return self.selector.css(query)

    def follow(self, url: Any, callback: Callable[..., Any] | None = None, method: str = 'GET', headers: Any = None, body: Any = None,
               cookies: Any = None, meta: Any = None, encoding: str | None = None, priority: int = 0,  # type: ignore[override]
               dont_filter: bool = False, errback: Callable[..., Any] | None = None, cb_kwargs: dict[str, Any] | None = None, flags: Any = None, *, formdata: Any = None, **kwargs: Any) -> Request:  # type: ignore[override]
        if isinstance(url, parsel.Selector):
            url = _url_from_selector(url)
        elif isinstance(url, parsel.SelectorList):
            raise ValueError("SelectorList is not supported")
        encoding = self.encoding if encoding is None else encoding
        return super().follow(
            url=url,
            callback=callback,
            method=method,
            headers=headers,
            body=body,
            cookies=cookies,
            meta=meta,
            encoding=encoding,
            priority=priority,
            dont_filter=dont_filter,
            errback=errback,
            cb_kwargs=cb_kwargs,
            flags=flags,
            formdata=formdata,
            **kwargs
        )

    def follow_all(self, urls: Any = None, callback: Callable[..., Any] | None = None, method: str = 'GET', headers: Any = None, body: Any = None,
                   cookies: Any = None, meta: Any = None, encoding: str | None = None, priority: int = 0,
                   dont_filter: bool = False, errback: Callable[..., Any] | None = None, cb_kwargs: dict[str, Any] | None = None, flags: Any = None,
                   css: str | None = None, xpath: str | None = None) -> Generator[Request, None, None]:
        arguments = [x for x in (urls, css, xpath) if x is not None]
        if len(arguments) != 1:
            raise ValueError(
                "Please supply exactly one of the following arguments: urls, css, xpath"
            )
        if not urls:
            if css:
                urls = self.css(css)
            if xpath:
                urls = self.xpath(xpath)
        if isinstance(urls, parsel.SelectorList):
            selectors = urls
            urls = []
            for sel in selectors:
                with suppress(_InvalidSelector):
                    urls.append(_url_from_selector(sel))
        return super().follow_all(
            urls=urls,
            callback=callback,
            method=method,
            headers=headers,
            body=body,
            cookies=cookies,
            meta=meta,
            encoding=encoding,
            priority=priority,
            dont_filter=dont_filter,
            errback=errback,
            cb_kwargs=cb_kwargs,
            flags=flags,
        )


class _InvalidSelector(ValueError):
    """
    Raised when a URL cannot be obtained from a Selector
    """


def _url_from_selector(sel: parsel.Selector) -> str:
    if isinstance(sel.root, str):
        # e.g. ::attr(href) result
        return strip_html5_whitespace(sel.root)
    if not hasattr(sel.root, 'tag'):
        raise _InvalidSelector("Unsupported selector: %s" % sel)
    if sel.root.tag not in ('a', 'link'):
        raise _InvalidSelector("Only <a> and <link> elements are supported; got <%s>" %
                               sel.root.tag)
    href = sel.root.get('href')
    if href is None:
        raise _InvalidSelector("<%s> element has no href attribute: %s" %
                               (sel.root.tag, sel))
    return strip_html5_whitespace(href)

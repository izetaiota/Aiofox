from __future__ import annotations

import copy
from typing import Any, Callable

from w3lib.url import safe_url_string


class Request:

    def __init__(self, url: str,
                 callback: Callable[..., Any] | None = None,
                 method: str = 'GET',
                 headers: Any = None,
                 body: Any = None,
                 json: Any = None,
                 cookies: Any = None,
                 meta: dict[str, Any] | None = None,
                 encoding: str = 'utf-8',
                 priority: int = 0,
                 dont_filter: bool = False,
                 errback: Callable[..., Any] | None = None, flags: Any = None, cb_kwargs: dict[str, Any] | None = None) -> None:
        self._encoding = encoding
        self.method = str(method).upper()
        self._set_url(url)
        self._set_body(body)
        self._set_json(json)

        assert isinstance(priority, int), "Request priority not an integer: %r" % priority
        self.priority = priority

        if callback is not None and not callable(callback):
            raise TypeError('callback must be a callable, got %s' %
                            type(callback).__name__)
        if errback is not None and not callable(errback):
            raise TypeError('errback must be a callable, got %s' %
                            type(errback).__name__)
        self.callback = callback
        self.errback = errback

        self.cookies = dict(cookies) if cookies else {}
        if headers is None:
            self.headers = {}
        elif type(headers) is dict:
            self.headers = dict(headers)
        else:
            self.headers = copy.copy(headers)
        self.dont_filter = dont_filter

        self._meta = dict(meta) if meta else None
        self._cb_kwargs = dict(cb_kwargs) if cb_kwargs else None
        self.flags = [] if flags is None else list(flags)

    @property
    def cb_kwargs(self) -> dict[str, Any]:
        if self._cb_kwargs is None:
            self._cb_kwargs = {}
        return self._cb_kwargs

    @property
    def meta(self) -> dict[str, Any]:
        if self._meta is None:
            self._meta = {}
        return self._meta

    def get(self, key: str, default: Any) -> Any:
        return self.meta.get(key, default)

    def _get_url(self) -> str:
        return self._url

    def _set_url(self, url: str) -> None:
        if not isinstance(url, str):
            raise TypeError(
                'Request url must be str or unicode, got %s:' % type(url).__name__)

        s = safe_url_string(url, self.encoding)
        self._url = s

        if ('://' not in self._url) and (not self._url.startswith('data:')):
            raise ValueError('Missing scheme in request url: %s' % self._url)

    url = property(_get_url, _set_url)

    def _get_body(self) -> Any:
        return self._body

    def _set_body(self, body: Any) -> None:
        self._body = body

    body = property(_get_body, _set_body)

    def _get_json(self) -> Any:
        return self._json
    
    def _set_json(self, json: Any) -> None:
        self._json = json

    json = property(_get_json, _set_json)

    @property
    def encoding(self) -> str:
        return self._encoding

    def __str__(self) -> str:
        return "<%s %s>" % (self.method, self.url)

    __repr__ = __str__

    def copy(self) -> Request:
        """Return a copy of this Request"""
        return self.replace()

    def replace(self, *args: Any, **kwargs: Any) -> Request:
        """Create a new Request with the same attributes except for those
        given new values.
        """
        for x in ['url', 'method', 'headers', 'body', 'json', 'cookies', 'meta', 'flags',
                  'encoding', 'priority', 'dont_filter', 'callback', 'errback', 'cb_kwargs']:
            kwargs.setdefault(x, getattr(self, x))
        cls = kwargs.pop('cls', self.__class__)
        return cls(*args, **kwargs)
